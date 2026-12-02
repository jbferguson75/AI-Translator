#!/usr/bin/env bash
# Import (if needed), translate, evaluate, refine, synthesize, review, and
# produce a side-by-side report for 1 Nephi chapter 1 using Ministral and Gemma.

set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-$ROOT/.venv/bin/python}"
AI_TRANSLATOR_BIN="${AI_TRANSLATOR_BIN:-$ROOT/.venv/bin/ai-translator}"
SCRIPTURE_BIN="${SCRIPTURE_BIN:-$ROOT/.venv/bin/scripture}"
TRANSLATION_CONFIG="${TRANSLATION_CONFIG:-$ROOT/ai-translator.toml}"
EVALUATION_CONFIG="${EVALUATION_CONFIG:-$ROOT/ai-translator-evaluation.toml}"
DATABASE="${DATABASE:-sqlite:///ai_translator.db}"
PROJECT="${PROJECT:-Book of Mormon - Simplified}"
SOURCE_JSON="${SOURCE_JSON:-}"
DOCUMENT_UUID="${DOCUMENT_UUID:-}"
TARGET_LOCALE="${TARGET_LOCALE:-en}"
READING_LEVEL="${READING_LEVEL:-4th grade}"
TASK_KIND="${TASK_KIND:-simplification}"
MODELS="${MODELS:-ministral,gemma}"
EVALUATOR_MODELS="${EVALUATOR_MODELS:-qwen}"
FIDELITY_JUDGE="${FIDELITY_JUDGE:-qwen}"
WORKFLOW_PROFILE="${WORKFLOW_PROFILE:-standard}"
case "$WORKFLOW_PROFILE" in
  standard)
    CORE_PLUGINS="fidelity,readability"
    REVISION_PLUGINS=(--plugins "$CORE_PLUGINS")
    REVIEW_LEVELS="${REVIEW_LEVELS:-2}"
    ;;
  comparison)
    CORE_PLUGINS="fidelity,readability,consistency"
    REVISION_PLUGINS=()
    REVIEW_LEVELS="${REVIEW_LEVELS:-1,2,3,4}"
    ;;
  *) echo "Unknown WORKFLOW_PROFILE: $WORKFLOW_PROFILE (use standard or comparison)" >&2; exit 1 ;;
esac
IFS=, read -r -a WRITERS <<< "$MODELS"
if (( ${#WRITERS[@]} < 2 )); then
  echo "Set MODELS to at least two comma-separated writer models." >&2
  exit 1
fi
AUTHOR_METADATA="${AUTHOR_METADATA:-$ROOT/plugins/scripture/src/scripture_plugin/data/authors.json}"
DOCTRINE_GLOSSARY="${DOCTRINE_GLOSSARY:-$ROOT/plugins/scripture/src/scripture_plugin/data/doctrine_glossary.json}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/reports/nephi-chapter1-$(date -u +%Y%m%dT%H%M%SZ)}"

for executable in "$PYTHON_BIN" "$AI_TRANSLATOR_BIN" "$SCRIPTURE_BIN"; do
  if [[ ! -x "$executable" ]]; then
    echo "Required executable not found: $executable" >&2
    exit 1
  fi
done
for file in "$TRANSLATION_CONFIG" "$EVALUATION_CONFIG" "$AUTHOR_METADATA" "$DOCTRINE_GLOSSARY"; do
  if [[ ! -f "$file" ]]; then
    echo "Required config file not found: $file" >&2
    exit 1
  fi
done

mkdir -p "$OUTPUT_DIR"
LOG_FILE="$OUTPUT_DIR/workflow.log"
exec > >(tee -a "$LOG_FILE") 2>&1
set -x
trap 'status=$?; echo "ERROR: command failed with exit $status at line ${LINENO}; see the preceding command output in $LOG_FILE" >&2' ERR

ai() { "$AI_TRANSLATOR_BIN" "$@"; }
scr() { "$SCRIPTURE_BIN" "$@"; }

capture() {
  local output_file="$1"
  shift
  set +e
  "$@" 2>&1 | tee "$output_file"
  local status="${PIPESTATUS[0]}"
  set -e
  return "$status"
}

extract_completed_ids() {
  local output_file="$1"
  local id_file="$2"
  sed -nE '/: completed, version /s/.*\[id ([[:xdigit:]-]{36})\].*/\1/p' \
    "$output_file" | awk '!seen[$0]++' > "$id_file"
}

echo "Starting 1 Nephi chapter 1 workflow at $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "Project: $PROJECT | Database: $DATABASE | Models: $MODELS | Profile: $WORKFLOW_PROFILE"
echo "Evaluators: $EVALUATOR_MODELS | Independent verse fidelity judge: $FIDELITY_JUDGE"
echo "Target: $TARGET_LOCALE ($TASK_KIND, $READING_LEVEL) | Review levels: $REVIEW_LEVELS"
echo "Reports and logs: $OUTPUT_DIR"

QUALITY_ARGS=(--translation-config "$TRANSLATION_CONFIG" --evaluation-config "$EVALUATION_CONFIG"
              --models "$MODELS" --judges "$EVALUATOR_MODELS" --fidelity-judge "$FIDELITY_JUDGE")
quality() {
  PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON_BIN" -u \
    "$ROOT/scripts/nephi_chapter1_quality.py" "$@" "${QUALITY_ARGS[@]}"
}

evaluate_core() {
  local version_id="$1"
  capture "$OUTPUT_DIR/$version_id-core-evaluation.log" ai evaluate "$version_id" \
    --config "$EVALUATION_CONFIG" --models "$EVALUATOR_MODELS" --plugins "$CORE_PLUGINS" \
    --verbose --database "$DATABASE"
}

quality preflight
ai db upgrade --database "$DATABASE"

if [[ -z "$DOCUMENT_UUID" ]]; then
  set +e
  DOCUMENT_UUID="$(PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON_BIN" - "$PROJECT" "$DATABASE" <<'PY'
import sys
from sqlalchemy import select
from ai_translator.db.models import Document, Project
from ai_translator.db.session import make_engine, make_session_factory

project_name, database = sys.argv[1], sys.argv[2]
engine = make_engine(database)
session = make_session_factory(engine)()
try:
    project = session.scalar(select(Project).where(Project.name == project_name))
    if project is None:
        raise SystemExit(f"No project named {project_name!r}. Create it with 'ai-translator project create'.")
    documents = list(session.scalars(select(Document).where(
        Document.project_id == project.id, Document.domain == "scripture",
    ).order_by(Document.created_at)))
    if len(documents) != 1:
        raise SystemExit(
            f"Expected one scripture document for {project_name!r}, found {len(documents)}. "
            "Set DOCUMENT_UUID explicitly."
        )
    print(documents[0].id)
finally:
    session.close()
    engine.dispose()
PY
  )"
  lookup_status=$?
  set -e
  if [[ "$lookup_status" != "0" ]]; then
    if [[ -z "$SOURCE_JSON" ]]; then
      echo "Document lookup failed. Set DOCUMENT_UUID, or set SOURCE_JSON to import a scripture JSON file." >&2
      exit "$lookup_status"
    fi
    import_output="$OUTPUT_DIR/import.log"
    capture "$import_output" ai import scripture "$SOURCE_JSON" \
      --project "$PROJECT" --source-locale en --database "$DATABASE"
    DOCUMENT_UUID="$(sed -nE 's/.*\(document ([[:xdigit:]-]{36})\).*/\1/p' "$import_output" | tail -n 1)"
  fi
fi

if [[ ! "$DOCUMENT_UUID" =~ ^[[:xdigit:]-]{36}$ ]]; then
  echo "DOCUMENT_UUID is not a UUID: $DOCUMENT_UUID" >&2
  exit 1
fi
echo "Using scripture document $DOCUMENT_UUID"

chapter_map="$OUTPUT_DIR/chapter-reference-map.json"
capture "$OUTPUT_DIR/chapter-reference-map.log" quality prepare \
  --database "$DATABASE" --document "$DOCUMENT_UUID" --output "$chapter_map"

translation_output="$OUTPUT_DIR/translate.log"
capture "$translation_output" ai translate "$DOCUMENT_UUID" \
  --book "1 Nephi" --chapter 1 \
  --target-locale "$TARGET_LOCALE" --task-kind "$TASK_KIND" \
  --reading-level "$READING_LEVEL" --models "$MODELS" \
  --chapter-map "$chapter_map" --config "$TRANSLATION_CONFIG" --verbose --database "$DATABASE"

ORIGINAL_IDS_FILE="$OUTPUT_DIR/original-version-ids.txt"
extract_completed_ids "$translation_output" "$ORIGINAL_IDS_FILE"
mapfile -t ORIGINAL_VERSION_IDS < "$ORIGINAL_IDS_FILE"
if (( ${#ORIGINAL_VERSION_IDS[@]} != ${#WRITERS[@]} )); then
  echo "Expected a completed original translation for each writer. See $translation_output" >&2
  exit 1
fi

ALL_VERSION_IDS=()
REFINED_VERSION_IDS=()
for index in "${!ORIGINAL_VERSION_IDS[@]}"; do
  original_id="${ORIGINAL_VERSION_IDS[index]}"
  refiners="${WRITERS[index]}"
  ALL_VERSION_IDS+=("$original_id")

  evaluate_core "$original_id"
  if [[ "$WORKFLOW_PROFILE" == comparison ]]; then
    refiners="$MODELS"
    capture "$OUTPUT_DIR/$original_id-scripture-evaluation.log" \
      scr evaluate "$original_id" --config "$EVALUATION_CONFIG" \
      --models "$EVALUATOR_MODELS" --author-metadata "$AUTHOR_METADATA" \
      --doctrine-glossary "$DOCTRINE_GLOSSARY" --verbose --database "$DATABASE"
  fi

  refinement_output="$OUTPUT_DIR/$original_id-refine.log"
  capture "$refinement_output" ai refine "$original_id" \
    --config "$TRANSLATION_CONFIG" --evaluation-config "$EVALUATION_CONFIG" \
    --models "$refiners" --evaluator-models "$EVALUATOR_MODELS" "${REVISION_PLUGINS[@]}" \
    --verbose --database "$DATABASE"
  refined_ids_file="$OUTPUT_DIR/$original_id-refined-version-ids.txt"
  extract_completed_ids "$refinement_output" "$refined_ids_file"
  mapfile -t refined_ids < "$refined_ids_file"
  IFS=, read -r -a selected_refiners <<< "$refiners"
  if (( ${#refined_ids[@]} != ${#selected_refiners[@]} )); then
    echo "Expected a completed refinement for each selected writer. See $refinement_output" >&2
    exit 1
  fi
  REFINED_VERSION_IDS+=("${refined_ids[@]}")
  ALL_VERSION_IDS+=("${refined_ids[@]}")
done

synthesizers="${WRITERS[0]}"
[[ "$WORKFLOW_PROFILE" == standard ]] || synthesizers="$MODELS"
synthesis_output="$OUTPUT_DIR/synthesize.log"
capture "$synthesis_output" ai synthesize "${REFINED_VERSION_IDS[@]}" \
  --config "$TRANSLATION_CONFIG" --evaluation-config "$EVALUATION_CONFIG" \
  --models "$synthesizers" --evaluator-models "$EVALUATOR_MODELS" "${REVISION_PLUGINS[@]}" \
  --verbose --database "$DATABASE"
SYNTHESIS_IDS_FILE="$OUTPUT_DIR/synthesized-version-ids.txt"
extract_completed_ids "$synthesis_output" "$SYNTHESIS_IDS_FILE"
mapfile -t SYNTHESIS_VERSION_IDS < "$SYNTHESIS_IDS_FILE"
IFS=, read -r -a selected_synthesizers <<< "$synthesizers"
if (( ${#SYNTHESIS_VERSION_IDS[@]} != ${#selected_synthesizers[@]} )); then
  echo "Expected a completed synthesis for each selected writer. See $synthesis_output" >&2
  exit 1
fi
ALL_VERSION_IDS+=("${SYNTHESIS_VERSION_IDS[@]}")
ai report side-by-side "${ORIGINAL_VERSION_IDS[0]}" "${REFINED_VERSION_IDS[0]}" "${SYNTHESIS_VERSION_IDS[0]}" \
  --output "$OUTPUT_DIR/primary-synthesis-comparison.md" --database "$DATABASE"

CANDIDATES=("${SYNTHESIS_VERSION_IDS[@]}")
if [[ "$WORKFLOW_PROFILE" == standard ]]; then
  CANDIDATES+=("${REFINED_VERSION_IDS[@]:1}")
fi
FINAL_IDS_FILE="$OUTPUT_DIR/final-candidate-version-ids.txt"
: > "$FINAL_IDS_FILE"
for candidate_id in "${CANDIDATES[@]}"; do
  quality_report="$OUTPUT_DIR/$candidate_id-verse-quality.json"
  capture "$OUTPUT_DIR/$candidate_id-verse-quality.log" \
    quality check --database "$DATABASE" --candidate "$candidate_id" --output "$quality_report"
  selection="$("$PYTHON_BIN" - "$quality_report" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    report = json.load(stream)
repair = report["repair"] or {}
print(report["selected_version_id"], repair.get("version_id", "") if "error" not in repair else "")
PY
  )"
  read -r selected_id repair_id <<< "$selection"
  if [[ -n "$repair_id" ]]; then
    ALL_VERSION_IDS+=("$repair_id")
    if [[ "$WORKFLOW_PROFILE" == comparison ]]; then
      evaluate_core "$repair_id"
    fi
  fi
  printf '%s\n' "$selected_id" >> "$FINAL_IDS_FILE"
  scr review-report "$selected_id" \
    --output "$OUTPUT_DIR/$selected_id-glossary-scan.md" \
    --author-metadata "$AUTHOR_METADATA" --doctrine-glossary "$DOCTRINE_GLOSSARY" \
    --database "$DATABASE"
  if [[ "$WORKFLOW_PROFILE" == standard && "$candidate_id" == "${CANDIDATES[0]}" ]]; then
    capture "$OUTPUT_DIR/$selected_id-scripture-evaluation.log" \
      scr evaluate "$selected_id" --config "$EVALUATION_CONFIG" --models "$EVALUATOR_MODELS" \
      --plugins "scripture.doctrinal_consistency,scripture.author_voice" \
      --author-metadata "$AUTHOR_METADATA" --doctrine-glossary "$DOCTRINE_GLOSSARY" \
      --verbose --database "$DATABASE"
  fi
  if [[ "$WORKFLOW_PROFILE" == comparison || "$candidate_id" == "${CANDIDATES[0]}" ]]; then
    capture "$OUTPUT_DIR/$selected_id-scripture-review.log" \
      scr review all "$selected_id" --levels "$REVIEW_LEVELS" \
      --config "$EVALUATION_CONFIG" --models "$EVALUATOR_MODELS" \
      --author-metadata "$AUTHOR_METADATA" --doctrine-glossary "$DOCTRINE_GLOSSARY" \
      --verbose --database "$DATABASE"
  fi
done

ai review compare "${ALL_VERSION_IDS[@]}" --database "$DATABASE" \
  > "$OUTPUT_DIR/evaluation-comparison.json"
ai report side-by-side "${ALL_VERSION_IDS[@]}" \
  --output "$OUTPUT_DIR/1-nephi-chapter-1-side-by-side.md" --database "$DATABASE"
while IFS= read -r synthesized_id; do
  [[ -n "$synthesized_id" ]] || continue
  ai report lineage "$synthesized_id" --output "$OUTPUT_DIR/$synthesized_id-lineage.json" \
    --database "$DATABASE"
done < <(awk '!seen[$0]++' "$SYNTHESIS_IDS_FILE" "$FINAL_IDS_FILE")

printf '%s\n' "${ALL_VERSION_IDS[@]}" > "$OUTPUT_DIR/all-version-ids.txt"
echo "Workflow completed at $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "Side-by-side report: $OUTPUT_DIR/1-nephi-chapter-1-side-by-side.md"
echo "Primary draft, refinement, and synthesis: $OUTPUT_DIR/primary-synthesis-comparison.md"
echo "Evaluation comparison: $OUTPUT_DIR/evaluation-comparison.json"
echo "Final draft IDs: $FINAL_IDS_FILE | See *-verse-quality.json for remaining review flags."
echo "All version IDs: $OUTPUT_DIR/all-version-ids.txt"
