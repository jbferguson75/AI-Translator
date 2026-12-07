# AI-Translator

AI-Translator is a local-first toolkit for translating and simplifying books with Ollama. It imports UTF-8 plain text as paragraphs and scripture JSON as verses. The CLI can generate drafts with multiple models, evaluate them, refine them, and combine candidates into a synthesis. SQLite stores source text, version history, evaluator feedback, and human review decisions.

**Translation Studio** is the local browser app for choosing sources and translation targets, reviewing text side by side, approving individual verses or paragraphs, and exporting approved chapters as a Markdown manuscript.

## Installation

Prerequisites for the CLI are Git, Python 3.15, and a running [Ollama](https://ollama.com/) installation that your terminal can reach. The chapter workflow script also needs Bash. On Windows, you can run Ollama natively and use WSL for the Python CLI and Bash commands. [Ollama for Windows](https://docs.ollama.com/windows)

From a Bash terminal:

```bash
git clone https://github.com/jbferguson75/AI-Translator.git
cd AI-Translator
python3.15 -m venv .venv
source .venv/bin/activate
python -m pip install -e . -e ./plugins/scripture
ai-translator --help
scripture --help
```

Activate the virtual environment again when you open a new terminal. For the test suite, install the development extra with `python -m pip install -e '.[dev]'` and run `python -m pytest -q`.

## Configuration

Copy the example files once, then edit the local copies:

```bash
cp -n ai-translator.example.toml ai-translator.toml
cp -n ai-translator-evaluation.example.toml ai-translator-evaluation.toml
```

| File | Settings |
| --- | --- |
| `ai-translator.toml` | Ollama URL, writer aliases and model tags, target language, task type, optional reading level, and context size. |
| `ai-translator-evaluation.toml` | Ollama URL, evaluator aliases and model tags, evaluation criteria, and batch size. |
| `gui-prototype/translation-options.json` | Translation Studio’s target choices. Each option has a stable ID, a label, and a locale. A reading level is optional. |

The examples use `http://localhost:11434`. If you run the CLI in WSL with native Windows Ollama, set `[ollama].base_url` in **both** TOML files to an address that reaches the Windows server. Ollama may need to listen on the Windows interface reachable from WSL. Test the endpoint from the same shell in which you run the CLI. [Ollama server configuration](https://docs.ollama.com/faq#how-do-i-configure-ollama-server)

```bash
curl -fsS http://localhost:11434/api/tags
```

Replace the URL in that check if you configured a different address. Run the model commands on the machine hosting Ollama. These tags match the selected writer and judge aliases used in the examples below:

```sh
ollama pull ministral-3:8b
ollama pull gemma3:4b
ollama pull qwen3.5:4b
ollama list
```

If your installed tags differ, set the corresponding `name` in the TOML files. The CLI examples select two writers with `--models ministral,gemma` and the judge with `--models qwen` on evaluation commands. The writer alias `ministral` loads `ministral-3:8b`. If you copied the translation config before the rename, change `[models.mistral]` to `[models.ministral]` and update the writer alias in `candidate_models`.

## Use the CLI

### Import and translate an ordinary book

Initialize the database and create a project, then import a UTF-8 text file. The import prints a document UUID.

```bash
ai-translator db upgrade
ai-translator project create "My Book" --source-locale en
ai-translator import document /path/to/book.txt --project "My Book" --domain literary --source-locale en
```

The plain-text importer splits the book into paragraph chunks while preserving their order and separators. For a fourth-grade English simplification, replace `DOCUMENT_UUID` with the import receipt’s ID:

```bash
ai-translator translate DOCUMENT_UUID --models ministral,gemma \
  --target-locale en --task-kind simplification --reading-level "4th grade" --verbose
```

For translation without a reading-level target, remove `target_reading_level` from the local translation TOML, pass `--task-kind translation`, and choose a target locale such as `es`. Add `--limit 5` for a quick test of the first five chunks. Those candidates are saved as partial versions.

### Evaluate, refine, and review

Use the version UUIDs printed by each command. Evaluate each initial draft you intend to refine or synthesize.

```bash
ai-translator evaluate VERSION_UUID --models qwen --verbose
ai-translator refine VERSION_UUID --models ministral,gemma --evaluator-models qwen --verbose
ai-translator synthesize VERSION_A_UUID VERSION_B_UUID \
  --models ministral,gemma --evaluator-models qwen --verbose
ai-translator report side-by-side VERSION_A_UUID VERSION_B_UUID --output comparison.md
ai-translator human-review create FINAL_CANDIDATE_UUID --name "Final review"
```

Use versions of the same translation task with identical source coverage when synthesizing. See [Refinement and synthesis](REFINEMENT.md) for version selection and [Human review](HUMAN_REVIEW.md) for recording approvals and corrections.

### Run the 1 Nephi chapter 1 example

The script expects a project named `Book of Mormon - Simplified` and a scripture JSON document containing 1 Nephi chapter 1. The source file is supplied separately. For a new project, import it first. See the [scripture JSON schema](IMPORTS.md).

```bash
ai-translator db upgrade
ai-translator project create "Book of Mormon - Simplified" --source-locale en
ai-translator import scripture /path/to/book-of-mormon.json \
  --project "Book of Mormon - Simplified"
bash scripts/run_nephi_chapter1_workflow.sh
```

If the project contains multiple scripture documents, set `DOCUMENT_UUID` to the import receipt's ID. The standard workflow builds a source-only chapter reference map, drafts and self-refines with Ministral and Gemma, and uses Ministral for synthesis. Qwen checks the primary and alternate for verse fidelity. After a repair it revisits the verses whose wording or supplied context changed and carries forward the rest. Doctrine, author voice, and chapter review run on the selected primary candidate.

Each timestamped run under `reports/` saves the workflow log, the all-candidate side-by-side report, the evaluation comparison, and `final-candidate-version-ids.txt` (primary first). The `primary-synthesis-comparison.md` report shows the primary draft, its refinement, and the synthesis before any repairs. Unresolved verse findings remain in the quality reports for human review. Set `WORKFLOW_PROFILE=comparison` before running the script for cross-model refinements, additional synthesis candidates, and broader automated checks.

## Use Translation Studio

Activate the virtual environment and initialize the database using the CLI steps above. Start Studio from the repository root and open [http://localhost:8765/](http://localhost:8765/).

```bash
.venv/bin/python gui-prototype/server.py
```

1. **Translate** opens the documents already in SQLite. Import a scripture JSON or UTF-8 text file into a project if needed. Choose a target and scope, then start a CLI job. The progress pane shows the current stage and recent log output.
2. **Review** opens the workflow’s selected candidate when one is available. Pick a saved version or an alternate to compare, then approve each verse or paragraph. Approval creates an auditable database decision. Finalize the section to place its approved snapshot in the manuscript.
3. **Manuscript** combines finalized sections for one source and target. Export them as Markdown, or run the browser-based book and global wording comparisons on the finalized text.

Use **Manuscript → Export HTML reader** to download a ZIP for the selected source and translation target. Extract the folder and open `index.html`, or upload its contents to a static host. The reader opens on a title and table of contents for the finalized sections. It displays one chapter at a time, and supports book and chapter menus, previous and next chapters, verse-by-verse original text, and a chapter-wide comparison. It works directly from a folder without a Studio connection.

To export independently of the Studio server, run:

```bash
.venv/bin/python gui-prototype/static_reader.py --document DOCUMENT_UUID --target en-grade-4 --output reader.zip
```

Studio uses the local SQLite database and both TOML configuration files by default. Pass `--database`, `--translation-config`, or `--evaluation-config` to use a different workspace. Plain-text documents in the database are reviewed as paragraph chunks under **Whole text**. Book and global wording checks are separate from the CLI translation jobs.

For scripture, Studio matches speaker voice notes from the source before drafting. The bundled notes cover Isaiah and King Benjamin. Add another speaker by name under `speakers` in `plugins/scripture/src/scripture_plugin/data/authors.json` with a `voice_profile` and optional `aliases`. Studio looks for attribution cues in the current and preceding source within the book. It applies notes only to the identified text, including speeches that continue across chapters. **Review** shows matched notes beside the draft and flags uncertain attributions. The existing author-voice evaluator checks those notes on the final draft.

In **Settings**, use **Check connections** to see the configured Ollama endpoints and installed model tags. Select a primary writer, alternate writer, and independent judge, then save the selection for future Studio runs. Advanced options such as context windows and timeouts come from the TOML files. Each run records its selected tags, endpoints, and model digests where available, and saves the effective CLI configuration in its run directory.

Use **Open demo workspace** to return to the simulated preview and any browser-only reviews made there.

### Access Studio over Tailscale

Keep Studio bound to loopback and use a private Tailscale Serve HTTPS proxy. Start Studio with the exact HTTPS address printed by Serve, including its external port if shown.

```bash
.venv/bin/python gui-prototype/server.py --trusted-origin https://YOUR-DEVICE.YOUR-TAILNET.ts.net:8765
```

On an Administrator PowerShell on the Windows host:

```powershell
& "$env:ProgramFiles\Tailscale\tailscale.exe" serve --bg --https=8765 http://127.0.0.1:8765
```

Studio has no separate sign-in. Use Tailscale access controls to limit who can reach the proxy. Read more in the [Tailscale Serve documentation](https://tailscale.com/docs/reference/tailscale-cli/serve).

## More documentation

- [Architecture](ARCHITECTURE.md) and [database schema](DATABASE.md)
- [Source imports](IMPORTS.md) and [translation](TRANSLATION.md)
- [Evaluation](EVALUATION.md) and [refinement](REFINEMENT.md)
- [Glossary and translation memory](GLOSSARY_MEMORY.md) and [human review](HUMAN_REVIEW.md)

## License

[MIT](LICENSE)
