"""Run existing translation CLI stages and retain a local progress log."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4


COMPLETED = re.compile(r"^.*: completed, version \d+,.*\[id ([0-9a-f-]{36})\]", re.I)


class StudioJobs:
    def __init__(self, root, database, directory, translation_config, evaluation_config):
        self.root = root
        self.database = database
        self.directory = directory
        self.translation_config = translation_config
        self.evaluation_config = evaluation_config
        self.lock = Lock()
        self.jobs = {}
        self.process = None
        directory.mkdir(parents=True, exist_ok=True)
        for path in sorted(directory.glob("*/job.json"), key=lambda item: item.stat().st_mtime):
            job = json.loads(path.read_text(encoding="utf-8"))
            if job["status"] in {"running", "cancelling"}:
                job.update(status="interrupted", message="The Studio server restarted. Saved candidates remain available.")
                self._save(job)
            self.jobs[job["id"]] = job

    def _save(self, job):
        destination = self.directory / job["id"] / "job.json"
        pending = destination.with_suffix(".tmp")
        pending.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        pending.replace(destination)

    def latest(self):
        with self.lock:
            if self.jobs:
                return self._view(next(reversed(self.jobs.values())))
        return None

    def _view(self, job):
        log = self.directory / job["id"] / "workflow.log"
        return {**job, "log": str(log), "tail": self._tail(log)}

    @staticmethod
    def _tail(log):
        if not log.is_file():
            return []
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 5000))
            return stream.read().decode("utf-8", errors="replace").splitlines()[-18:]

    def start(self, request):
        with self.lock:
            if any(job["status"] in {"running", "cancelling"} for job in self.jobs.values()):
                raise ValueError("A Studio job is already running.")
            job = {
                "id": str(uuid4()), "status": "running", "message": "Starting translation",
                "completed": 0, "total": len(request["sections"]) * 7,
                "request": request, "selected": [], "created": datetime.now(timezone.utc).isoformat(),
            }
            (self.directory / job["id"]).mkdir()
            self.jobs[job["id"]] = job
            self._save(job)
            Thread(target=self._work, args=(job,), daemon=True).start()
            return self._view(job)

    def cancel(self):
        with self.lock:
            job = next(reversed(self.jobs.values()), None)
            if not job or job["status"] != "running":
                raise ValueError("There is no running Studio job.")
            job.update(status="cancelling", message="Stopping this Studio job")
            self._save(job)
            if self.process and self.process.poll() is None:
                self._terminate(self.process)
            return self._view(job)

    @staticmethod
    def _terminate(process):
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            process.terminate()

    def _stage(self, job, label, argv, *, candidates=0, advance=True):
        log_path = self.directory / job["id"] / "workflow.log"
        with self.lock:
            if job["status"] == "cancelling":
                raise InterruptedError
            job["message"] = label
            self._save(job)
            process = subprocess.Popen(
                argv, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", start_new_session=os.name == "posix",
                env={**os.environ, "NO_COLOR": "1", "PYTHONUNBUFFERED": "1"},
            )
            self.process = process
        ids = []
        failed = False
        with log_path.open("a", encoding="utf-8", buffering=1) as log, process.stdout:
            print(f"\n{label}", file=log)
            for line in process.stdout:
                log.write(line)
                match = COMPLETED.match(line)
                if match:
                    ids.append(match[1])
                if line.lstrip().startswith("error:") or ": failed;" in line or ": partial;" in line:
                    failed = True
            code = process.wait()
        with self.lock:
            self.process = None
            if job["status"] == "cancelling":
                raise InterruptedError
            if code or failed or len(ids) < candidates:
                raise RuntimeError(f"{label} did not complete. See the workflow log.")
            if advance:
                job["completed"] += 1
                self._save(job)
        return ids[:candidates] if candidates else ids

    def _cli(self, command, *args):
        module = "ai_translator.interfaces.cli" if command == "ai-translator" else "scripture_plugin.cli"
        if command == "ai-translator":
            executable = [sys.executable, "-c", "from ai_translator.interfaces.cli import run; run()"]
        else:
            executable = [sys.executable, "-m", module]
        return [*executable, *map(str, args), "--database", self.database]

    def _writer_config(self, target, job_directory):
        source = self.translation_config
        if target.get("readingLevel"):
            return source
        # The CLI inherits a configured reading level when the option is omitted.
        text = source.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^\s*target_reading_level\s*=.*$", "", text)
        # Preserve the semantics of any custom prompt path in the copied configuration.
        text = re.sub(r'(?m)^(\s*prompt_file\s*=\s*)["\']([^"\']+)["\']',
                      lambda match: match[1] + json.dumps(str((source.parent / match[2]).resolve())), text)
        path = job_directory / "translation.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def _work(self, job):
        request = job["request"]
        directory = self.directory / job["id"]
        try:
            config = self._writer_config(request["target"], directory)
            writers = request["writers"]
            judge = request["judge"]
            full = request["profile"] == "comparison"
            plugins = "fidelity,readability,consistency" if full else "fidelity,readability"
            revision_plugins = [] if full else ["--plugins", plugins]
            for section in request["sections"]:
                name = section["title"]
                scopes = ["--book", section["book"], "--chapter", section["number"]] if section.get("book") else []
                reading = request["target"].get("readingLevel")
                reading_args = ["--reading-level", reading] if reading else []
                chapter_map = directory / f"{section['id']}-references.json"
                specialized_quality = section.get("book") == "1 Nephi" and section["number"] == 1
                if specialized_quality:
                    self._stage(job, f"{name} · Source context",
                                [sys.executable, "-u", self.root / "scripts/nephi_chapter1_quality.py", "prepare",
                                 "--database", self.database, "--document", request["document"],
                                 "--output", chapter_map, "--translation-config", config,
                                 "--evaluation-config", self.evaluation_config, "--models", ",".join(writers),
                                 "--judges", judge, "--fidelity-judge", judge], advance=False)
                if section.get("book"):
                    self._stage(job, f"{name} · Match speaker voice notes",
                                [sys.executable, "-u", self.root / "scripts/speaker_voice_map.py",
                                 "--database", self.database, "--document", request["document"],
                                 "--book", section["book"], "--chapter", str(section["number"]),
                                 "--evaluation-config", self.evaluation_config, "--judge", judge,
                                 "--output", chapter_map], advance=False)
                context = ["--chapter-map", chapter_map] if chapter_map.is_file() else []
                drafts = self._stage(job, f"{name} · Generate drafts", self._cli(
                    "ai-translator", "translate", request["document"], *scopes, *reading_args, *context,
                    "--target-locale", request["target"]["locale"], "--task-kind",
                    "simplification" if reading else "translation", "--config", config,
                    "--models", ",".join(writers), "--verbose"), candidates=2)
                for index, version in enumerate(drafts):
                    self._stage(job, f"{name} · Evaluate {writers[index]} draft", self._cli(
                        "ai-translator", "evaluate", version, "--config", self.evaluation_config,
                        "--models", judge, "--plugins", plugins, "--verbose"))
                revised = []
                for index, version in enumerate(drafts):
                    refiners = writers if full else [writers[index]]
                    revised.extend(self._stage(job, f"{name} · Refine {writers[index]} draft", self._cli(
                        "ai-translator", "refine", version, "--config", config, "--evaluation-config", self.evaluation_config,
                        "--models", ",".join(refiners), "--evaluator-models", judge,
                        *revision_plugins, "--verbose"), candidates=len(refiners)))
                synthesizers = writers if full else writers[:1]
                syntheses = self._stage(job, f"{name} · Synthesize drafts", self._cli(
                    "ai-translator", "synthesize", *revised, "--config", config, "--evaluation-config",
                    self.evaluation_config, "--models", ",".join(synthesizers), "--evaluator-models", judge,
                    *revision_plugins, "--verbose"), candidates=len(synthesizers))
                primary = syntheses[0]
                self._stage(job, f"{name} · Save synthesis comparison", self._cli(
                    "ai-translator", "report", "side-by-side", drafts[0], revised[0], primary,
                    "--output", directory / f"{primary}-synthesis-comparison.md"), advance=False)
                alternate = syntheses[1] if full else revised[1]
                if specialized_quality:
                    report = directory / f"{primary}-verse-quality.json"
                    self._stage(job, f"{name} · Verify and repair verse findings",
                                [sys.executable, "-u", self.root / "scripts/nephi_chapter1_quality.py", "check",
                                 "--database", self.database, "--candidate", primary, "--output", report,
                                 "--translation-config", config, "--evaluation-config", self.evaluation_config,
                                 "--models", ",".join(writers), "--judges", judge, "--fidelity-judge", judge],
                                advance=False)
                    primary = json.loads(report.read_text(encoding="utf-8"))["selected_version_id"]
                if section.get("book"):
                    if not full:
                        self._stage(job, f"{name} · Check doctrine and voice", self._cli(
                            "scripture", "evaluate", primary, "--config", self.evaluation_config,
                            "--models", judge, "--plugins", "scripture.doctrinal_consistency,scripture.author_voice",
                            "--verbose"), advance=False)
                    self._stage(job, f"{name} · Scan glossary wording", self._cli(
                        "scripture", "review-report", primary,
                        "--output", directory / f"{primary}-glossary-scan.md"), advance=False)
                    self._stage(job, f"{name} · Scripture checks", self._cli(
                        "scripture", "review", "all", primary, "--levels", "2" if specialized_quality else "1,2",
                        "--config", self.evaluation_config, "--models", judge, "--verbose"))
                else:
                    with self.lock:
                        job["completed"] += 1  # Synthesis already evaluates fidelity and readability.
                with self.lock:
                    job["selected"].append({"section": section["id"], "primary": primary, "alternate": alternate})
                    self._save(job)
            with self.lock:
                job.update(status="completed", message="Translation completed. Open Review to compare the saved candidates.")
                self._save(job)
        except (Exception, InterruptedError) as error:
            with self.lock:
                cancelled = isinstance(error, InterruptedError) or job["status"] == "cancelling"
                job.update(status="cancelled" if cancelled else "failed",
                           message="Job stopped. Saved candidates remain available." if cancelled else str(error))
                self._save(job)
