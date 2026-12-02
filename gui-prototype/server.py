"""Local Translation Studio web server and its database-backed actions."""

from __future__ import annotations

import argparse
import json
import mimetypes
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ai_translator.db.models import Book, Chapter, Chunk, Document, Project, PublishedOutput, Translation, TranslationSegment, TranslationVersion
from ai_translator.db.session import make_engine, make_session_factory, sqlite_url
from ai_translator.evaluation.config import EvaluationConfig
from ai_translator.evaluation.errors import EvaluationError
from ai_translator.glossary.service import GlossaryService
from ai_translator.importing.errors import SourceImportError
from ai_translator.importing.services import SourceImportService
from ai_translator.review.service import HumanReviewService
from ai_translator.translation.config import TranslationConfig
from ai_translator.translation.errors import TranslationError
from ai_translator.translation.verse_context import speaker_voice_notes

from studio_jobs import StudioJobs


STATIC = Path(__file__).resolve().parent
ROOT = STATIC.parent
PUBLISH_FORMAT = "studio-section-v1"
STUDIO_REVIEW = "Translation Studio"
ASSETS = {
    "index.html", "app.js", "styles.css", "plain-text.js", "sample-chapter.js",
    "scripture-json.js", "translation-options.json", "live.js",
}


class Studio:
    def __init__(self, database, translation, evaluation, runs):
        self.sessions = make_session_factory(make_engine(database))
        self.translation_config = translation
        self.evaluation_config = evaluation
        self.jobs = StudioJobs(ROOT, database, runs, translation, evaluation)
        self.writes = Lock()

    @staticmethod
    def target(key):
        options = json.loads((STATIC / "translation-options.json").read_text(encoding="utf-8"))
        entry = next((item for item in options if item["id"] == key), None)
        if not entry:
            raise ValueError("Select a configured translation target.")
        return entry

    @staticmethod
    def require(session, model, key, label):
        item = session.get(model, UUID(str(key)))
        if item is None:
            raise ValueError(f"{label} was not found.")
        return item

    def catalog(self, session, _data):
        projects = session.scalars(select(Project).order_by(Project.name)).all()
        docs = session.scalars(select(Document).order_by(Document.title)).all()
        return {
            "projects": [{"id": str(p.id), "name": p.name} for p in projects],
            "documents": [{"id": str(d.id), "title": d.title, "locale": d.source_locale,
                           "kind": "scripture" if d.domain == "scripture" else "text",
                           "project": str(d.project_id)} for d in docs],
            "job": self.jobs.latest(),
        }

    def sections(self, session, data):
        document = self.require(session, Document, data["document"], "Source document")
        if document.domain != "scripture":
            return [{"id": "whole", "title": "Whole text",
                     "count": session.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == document.id))}]
        rows = session.execute(select(Book, Chapter, func.count(Chunk.id)).join(Chapter, Chapter.book_id == Book.id)
                               .join(Chunk, Chunk.chapter_id == Chapter.id).where(Book.document_id == document.id)
                               .group_by(Book.id, Chapter.id).order_by(Book.ordinal, Chapter.ordinal))
        return [{"id": str(chapter.id), "book": book.title, "number": chapter.ordinal,
                 "title": f"{book.title} {chapter.ordinal}", "count": count}
                for book, chapter, count in rows]

    def import_source(self, session, data):
        text = data.get("text")
        filename = str(data.get("filename", "")).replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(filename).suffix.lower()
        if suffix not in {".json", ".txt"} or not isinstance(text, str) or not text.strip():
            raise ValueError("Upload a nonempty UTF-8 text or scripture JSON file.")
        if data.get("project"):
            project = self.require(session, Project, data["project"], "Project")
        else:
            name = str(data.get("projectName", "")).strip()
            if not name or len(name) > 200:
                raise ValueError("Choose a project or enter a name for a new project.")
            project = session.scalar(select(Project).where(Project.name == name))
            if project is None:
                project = Project(name=name)
                session.add(project)
                session.flush()
        locale = str(data.get("locale", "")).strip()
        if len(locale) > 35:
            raise ValueError("The source locale is too long.")
        service = SourceImportService(session)
        with tempfile.TemporaryDirectory(prefix="studio-source-") as temp:
            path = Path(temp) / f"source{suffix}"
            path.write_text(text.removeprefix("\ufeff"), encoding="utf-8", newline="")
            if suffix == ".json":
                receipt = service.import_scripture(project_id=project.id, path=path, source_locale=locale or None)
            else:
                receipt = service.import_document(project_id=project.id, path=path,
                    source_locale=locale or project.default_source_locale, domain="literary", title=Path(filename).stem)
        return {"id": str(receipt.document_id), "title": receipt.title, "count": receipt.source_units}

    def _scope(self, session, data):
        document = self.require(session, Document, data["document"], "Source document")
        target = self.target(data["target"])
        section = next((entry for entry in self.sections(session, data) if entry["id"] == data["section"]), None)
        if not section:
            raise ValueError("Select a section belonging to this document.")
        return document, target, section

    @staticmethod
    def _match_translation(translation, document, target):
        return (translation.document_id == document.id and translation.target_locale == target["locale"]
                and translation.target_reading_level == target.get("readingLevel"))

    @staticmethod
    def _chunk_filter(document, section):
        return [Chunk.document_id == document.id, *(
            [Chunk.chapter_id == UUID(section["id"])] if section["id"] != "whole" else []
        )]

    @staticmethod
    def _version_item(version):
        manifest = version.run_manifest or {}
        model = manifest.get("model_name") or (version.model_run.model_name if version.model_run else None)
        return {"id": str(version.id), "number": version.version_number, "kind": version.artifact_kind,
                "model": model or "Human", "created": version.created_at.isoformat()}

    def _recommendations(self, document, target, section, ids):
        for job in reversed(tuple(self.jobs.jobs.values())):
            request = job["request"]
            if request["document"] == str(document.id) and request["target"]["id"] == target["id"]:
                selection = next((entry for entry in job["selected"] if entry["section"] == section["id"]), None)
                if selection and selection["primary"] in ids:
                    return selection["primary"], selection["alternate"]
        if section.get("book") == "1 Nephi" and section.get("number") == 1:
            for path in sorted((ROOT / "reports").glob("nephi-chapter1-*/final-candidate-version-ids.txt"), reverse=True):
                candidates = [value for value in path.read_text(encoding="utf-8").split() if value in ids]
                if candidates:
                    return candidates[0], candidates[1] if len(candidates) > 1 else None
        return None, None

    @staticmethod
    def _version_filters(document, target):
        return [Translation.document_id == document.id, Translation.target_locale == target["locale"],
                Translation.target_reading_level == target.get("readingLevel")]

    def versions(self, session, data):
        document, target, section = self._scope(session, data)
        rows = session.scalars(select(TranslationVersion).join(Translation)
            .join(TranslationSegment).join(Chunk, Chunk.id == TranslationSegment.chunk_id)
            .where(*self._version_filters(document, target), *self._chunk_filter(document, section),
                   TranslationVersion.status.in_(("completed", "approved", "reviewed")))
            .group_by(TranslationVersion.id).having(func.count(TranslationSegment.id) == section["count"])
            .order_by(TranslationVersion.created_at.desc(), TranslationVersion.version_number.desc())).all()
        ids = {str(v.id) for v in rows}
        primary, alternate = self._recommendations(document, target, section, ids)
        synthesised = [v for v in rows if v.artifact_kind == "SYNTHESIZED_TRANSLATION"]
        if not primary and (synthesised or rows):
            primary = str((synthesised or rows)[0].id)
        if not alternate or alternate not in ids or alternate == primary:
            alternate = next((str(v.id) for v in synthesised if str(v.id) != primary), None)
        return {"versions": [self._version_item(v) for v in rows], "primary": primary, "alternate": alternate}

    def _version(self, session, data, document, target, key="version"):
        version = self.require(session, TranslationVersion, data[key], "Translation version")
        if not self._match_translation(version.translation, document, target):
            raise ValueError("The version does not belong to this source and target.")
        return version

    @staticmethod
    def _review_pass(service, version):
        return next((item for item in service.list_passes(translation_version_id=version.id)
                     if item.name == STUDIO_REVIEW), None)

    def _segment_rows(self, session, version, document, section):
        return session.execute(select(Chunk, TranslationSegment.target_text)
            .join(TranslationSegment, TranslationSegment.chunk_id == Chunk.id)
            .where(TranslationSegment.translation_version_id == version.id, *self._chunk_filter(document, section))
            .order_by(Chunk.ordinal)).all()

    def review(self, session, data):
        document, target, section = self._scope(session, data)
        version = self._version(session, data, document, target)
        service = HumanReviewService(session)
        review_pass = self._review_pass(service, version)
        events = {item.chunk_id: item for item in service.items(review_pass.id)} if review_pass else {}
        alternate = {}
        if data.get("alternate"):
            alt_version = self._version(session, data, document, target, "alternate")
            alternate = {chunk.id: value for chunk, value in self._segment_rows(session, alt_version, document, section)}
        rows = self._segment_rows(session, version, document, section)
        if len(rows) != section["count"]:
            raise ValueError("This version does not cover the full section.")
        findings = self._saved_findings(document, version)
        reference_map = (version.run_manifest or {}).get("chapter_reference_map", {})
        items = []
        for chunk, text in rows:
            event = events.get(chunk.id)
            context = reference_map.get(chunk.stable_key, {})
            warnings = list(findings.get(chunk.stable_key, []))
            if context.get("speaker_warning"):
                warnings.append(context["speaker_warning"])
            items.append({"id": str(chunk.id), "key": chunk.stable_key, "source": chunk.source_text,
                          "label": f"{section['title']}:{chunk.locator['verse']}" if section.get("book") else f"Paragraph {chunk.ordinal}",
                          "text": event.candidate_text if event else text, "alternate": alternate.get(chunk.id),
                          "status": event.status if event else "pending", "event": str(event.review_event_id) if event else None,
                          "proposal": event.correction if event and event.status == "needs_revision" else None,
                          "findings": warnings, "speakerNotes": speaker_voice_notes(context, chunk.source_text)})
        return {"version": self._version_item(version), "items": items, "pass": str(review_pass.id) if review_pass else None,
                "glossary": self.glossary_entries(session, document, target)}

    def _saved_findings(self, document, version):
        if document.domain != "scripture":
            return {}
        version_id = str(version.id)
        prior_runs = (ROOT / "reports").glob("nephi-chapter1-*/*-verse-quality.json")
        studio_runs = self.jobs.directory.glob("*/*-verse-quality.json")
        for path in [*studio_runs, *prior_runs]:
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            stage = next((part for part in (report.get("initial"), report.get("repair"))
                          if part and part.get("version_id") == version_id and "flagged_verses" in part), None)
            if stage is not None:
                return {row["key"]: list(dict.fromkeys([
                    *row.get("reasons", []),
                    *(issue["description"] for issue in row.get("verified_meaning_issues", [])),
                ])) for row in stage["flagged_verses"]}
        return {}

    def decide(self, session, data):
        document, target, section = self._scope(session, data)
        version = self._version(session, data, document, target)
        chunk_id = UUID(data["chunk"])
        if not any(chunk.id == chunk_id for chunk, _ in self._segment_rows(session, version, document, section)):
            raise ValueError("The review item does not belong to this section.")
        service = HumanReviewService(session)
        review_pass = self._review_pass(service, version)
        fresh = review_pass is None
        if fresh:
            review_pass, _ = service.create_pass(translation_version_id=version.id, name=STUDIO_REVIEW)
        item = next(item for item in service.items(review_pass.id) if item.chunk_id == chunk_id)
        if (not fresh and data.get("event") != str(item.review_event_id)) or (fresh and data.get("event")):
            raise ValueError("This review item changed. Reload Review and try again.")
        status = data["status"]
        if status not in {"approved", "needs_revision", "pending"}:
            raise ValueError("Unsupported review decision.")
        text = data.get("text")
        if not isinstance(text, str) or (status == "approved" and not text.strip()):
            raise ValueError("Enter text before approving.")
        correction = text if text.strip() and text != item.candidate_text and status != "pending" else None
        event = service.decide(review_event_id=item.review_event_id, status=status, reviewer="translation-studio",
                               correction=correction, override_reason="Edited in Translation Studio" if correction else None)
        return {"event": str(event.id), "status": event.status}

    def finalize(self, session, data):
        document, target, section = self._scope(session, data)
        version = self._version(session, data, document, target)
        service = HumanReviewService(session)
        review_pass = self._review_pass(service, version)
        chunk_ids = {chunk.id for chunk, _ in self._segment_rows(session, version, document, section)}
        items = [item for item in service.items(review_pass.id) if item.chunk_id in chunk_ids] if review_pass else []
        if len(items) != section["count"] or any(item.status != "approved" for item in items):
            raise ValueError("Approve all items in this section before finalizing.")
        versions = [session.get(TranslationVersion, item.resulting_translation_version_id) for item in items]
        latest = max(versions, key=lambda candidate: candidate.version_number)
        artifact = f"studio-section:{section['id']}"
        record = PublishedOutput(document_id=document.id, translation_version_id=latest.id,
            target_locale=target["locale"], output_format=PUBLISH_FORMAT, content_hash=latest.content_hash,
            artifact_uri=artifact, published_by="translation-studio")
        session.add(record)
        return {"version": str(latest.id), "number": latest.version_number}

    def manuscript(self, session, data):
        document = self.require(session, Document, data["document"], "Source document")
        target = self.target(data["target"])
        sections = self.sections(session, data)
        rows = session.scalars(select(PublishedOutput).join(TranslationVersion).join(Translation)
            .where(PublishedOutput.document_id == document.id, PublishedOutput.output_format == PUBLISH_FORMAT,
                   *self._version_filters(document, target))
            .order_by(PublishedOutput.published_at.desc(), PublishedOutput.id.desc())).all()
        published = {}
        for row in rows:
            published.setdefault(row.artifact_uri, row)
        manuscript = []
        scripture = document.domain == "scripture"
        for section in sections:
            row = published.get(f"studio-section:{section['id']}")
            if row is None:
                continue
            version = session.get(TranslationVersion, row.translation_version_id)
            items = []
            for chunk, text in self._segment_rows(session, version, document, section):
                verse = chunk.locator["verse"] if scripture else None
                label = f"{section['title']}:{verse}" if verse is not None else f"Paragraph {chunk.ordinal}"
                items.append({"id": str(chunk.id), "source": chunk.source_text, "text": text,
                              "label": label, "verse": verse})
            manuscript.append({**section, "published": str(row.id), "items": items})
        return manuscript

    @staticmethod
    def glossary_entries(session, document, target):
        service = GlossaryService(session)
        return [{"source": entry.source_term, "preferred": entry.target_term,
                 "kind": "required" if entry.notes and "Studio: required" in entry.notes else "preferred"}
                for entry in service.entries_for_scope(document.project_id, document.source_locale, target["locale"])]

    def approve_glossary(self, session, data):
        document = self.require(session, Document, data["document"], "Source document")
        target = self.target(data["target"])
        source, preferred, kind = data["source"].strip(), data["preferred"].strip(), data["kind"]
        if not source or not preferred or kind not in {"required", "preferred"}:
            raise ValueError("Enter a source phrase, preferred wording, and a rule type.")
        service = GlossaryService(session)
        note = f"Studio: {kind}"
        current = next((entry for entry in service.entries_for_scope(document.project_id, document.source_locale, target["locale"])
                        if entry.source_term.casefold() == source.casefold()), None)
        if current:
            service.update_entry(current.id, preferred_translation=preferred, priority=100 if kind == "required" else 10,
                                 notes=f"{current.notes.split(' | Studio:')[0]} | {note}" if current.notes and not current.notes.startswith("Studio:") else note)
        else:
            glossaries = service.list_for_project(document.project_id)
            glossary = next((item for item in glossaries if item.name == STUDIO_REVIEW and
                             item.source_locale == document.source_locale and item.target_locale == target["locale"]), None)
            if glossary is None:
                glossary = service.create(project_id=document.project_id, name=STUDIO_REVIEW,
                                           source_locale=document.source_locale, target_locale=target["locale"])
            service.add_entry(glossary_id=glossary.id, source_term=source, preferred_translation=preferred,
                              priority=100 if kind == "required" else 10, notes=note)
        return self.glossary_entries(session, document, target)

    def start_job(self, session, data):
        document = self.require(session, Document, data["document"], "Source document")
        target = self.target(data["target"])
        if data.get("profile") not in {"standard", "comparison"}:
            raise ValueError("Select a workflow.")
        offered = self.sections(session, data)
        start = next((index for index, section in enumerate(offered) if section["id"] == data["first"]), None)
        end = next((index for index, section in enumerate(offered) if section["id"] == data["last"]), None)
        if start is None or end is None or start > end or offered[start].get("book") != offered[end].get("book"):
            raise ValueError("Select a valid section range within one book.")
        translation = TranslationConfig.from_file(self.translation_config)
        evaluation = EvaluationConfig.from_file(self.evaluation_config)
        writers = translation.resolve_models(["ministral", "gemma"])
        judge, = evaluation.resolve_models(["qwen"])
        if judge.model_name in {writer.model_name for writer in writers}:
            raise ValueError("Configure an independent Qwen judge.")
        return self.jobs.start({
            "document": str(document.id), "target": target, "profile": data["profile"],
            "sections": offered[start:end + 1], "writers": [writer.alias for writer in writers], "judge": judge.alias,
        })

class Handler(BaseHTTPRequestHandler):
    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _local_request(self):
        return self.headers.get("Host") in self.server.hosts and self.headers.get("Origin") in {
            None, *(f"http://{host}" for host in self.server.hosts),
        }

    def do_GET(self):
        if not self._local_request():
            return self._json({"error": "Use the local Studio address."}, 403)
        name = urlsplit(self.path).path.removeprefix("/") or "index.html"
        if name not in ASSETS:
            return self._json({"error": "Resource not found."}, 404)
        body = (STATIC / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self._local_request() or self.headers.get_content_type() != "application/json":
            return self._json({"error": "Use the local Studio interface."}, 403)
        studio = self.server.studio
        routes = {
            "/api/catalog": studio.catalog, "/api/sections": studio.sections, "/api/import": studio.import_source,
            "/api/versions": studio.versions, "/api/review": studio.review, "/api/decide": studio.decide,
            "/api/finalize": studio.finalize, "/api/manuscript": studio.manuscript,
            "/api/glossary": studio.approve_glossary, "/api/start": studio.start_job,
            "/api/progress": lambda _session, _data: studio.jobs.latest(),
            "/api/cancel": lambda _session, _data: studio.jobs.cancel(),
        }
        route = urlsplit(self.path).path
        if route not in routes:
            return self._json({"error": "Action not found."}, 404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 20 * 1024 * 1024:
                raise ValueError("The request is empty or exceeds 20 MB.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            writes = route in {"/api/import", "/api/decide", "/api/finalize", "/api/glossary"}
            if writes:
                with studio.writes, studio.sessions.begin() as session:
                    result = routes[route](session, data)
            else:
                with studio.sessions() as session:
                    result = routes[route](session, data)
        except (ValueError, KeyError, TypeError, SourceImportError, TranslationError, EvaluationError) as error:
            return self._json({"error": str(error)}, 400)
        except (OSError, SQLAlchemyError) as error:
            self.log_error("%s", error)
            return self._json({"error": "Studio could not access its local files or database. See the server log."}, 500)
        return self._json(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "ai_translator.db")
    parser.add_argument("--translation-config", type=Path, default=ROOT / "ai-translator.toml")
    parser.add_argument("--evaluation-config", type=Path, default=ROOT / "ai-translator-evaluation.toml")
    parser.add_argument("--runs", type=Path, default=ROOT / "reports" / "studio-runs")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("Initialize the selected database with ai-translator db upgrade first.")
    studio = Studio(sqlite_url(args.database), args.translation_config.resolve(), args.evaluation_config.resolve(), args.runs.resolve())
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.studio = studio
        port = server.server_port
        server.hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        print(f"Translation Studio listening at http://localhost:{port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            active = studio.jobs.latest()
            if active and active["status"] == "running":
                studio.jobs.cancel()


if __name__ == "__main__":
    main()
