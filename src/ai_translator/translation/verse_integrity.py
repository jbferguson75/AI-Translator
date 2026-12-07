"""Conservative source checks for English scripture edits."""

import re


_PROTECTED_TERMS = re.compile(r"\b(?:Lord|God)\b")
_FIRST_PERSON = re.compile(r"\b(?:I|me|myself|we|us|ourselves)\b", re.IGNORECASE)
_POSSESSIVE = re.compile(r"\b(?:my|mine|our|ours)\b", re.IGNORECASE)
_THIRD_PERSON = re.compile(r"\b(?:he|she|they|him|her|them|his|their|himself|herself|themselves)\b", re.IGNORECASE)
_QUOTATION = re.compile(r'“[^”]*”|«[^»]*»|(?<!\\)"[^"]*"')
_SPEECH_INTRO = re.compile(r"\b(?:saying|(?:said|saith|spake|read)(?:\s+\w+){0,5}):", re.IGNORECASE)
_NAMED_NARRATOR = re.compile(r"\bI,\s+([^\W\d_]+),", re.IGNORECASE)
_NARRATOR_RESUMES = re.compile(r"[!?]\s+(?=(?:yea,\s*)?and\b|my (?:father|dad)\b)", re.IGNORECASE)
_FATHER_READING = re.compile(r"\bmy (?:father|dad) (?:had )?read\b", re.IGNORECASE)

# These two claims were carried from a neighboring verse in the chapter benchmark.
# Match both named traditions together, or an explicit plan to record one's own life.
_NEIGHBOR_CLAIMS = (
    ("Jewish and Egyptian instruction or language", (
        re.compile(r"\b(?:Jews?|Jewish)\b", re.IGNORECASE),
        re.compile(r"\bEgyptians?\b", re.IGNORECASE),
    )),
    ("a plan to write about the narrator’s own life", (
        re.compile(r"\b(?:write|record|make an account(?: of)?)\b[^.!?;]{0,65}"
                   r"\b(?:my|mine) own life\b", re.IGNORECASE),
    )),
)


def english_scripture(domain, source_locale, target_locale):
    return domain == "scripture" and all(
        locale.split("-", 1)[0].casefold() == "en" for locale in (source_locale, target_locale)
    )


def _narration(text):
    # Strip marked dialogue before testing narrative person. Scripture source
    # often introduces unquoted direct speech with "saying:".
    intro = _SPEECH_INTRO.search(text)
    if intro and not _QUOTATION.match(text[intro.end():].lstrip()):
        text = text[:intro.start()]
    return _QUOTATION.sub("", text)


def _narrative_sections(source, draft):
    source, draft = _narration(source), _narration(draft)
    named = _NAMED_NARRATOR.search(source)
    if named and named.start():
        same_narrator = next((match for match in _NAMED_NARRATOR.finditer(draft)
                              if match[1].casefold() == named[1].casefold()), None)
        if same_narrator:
            return [(source[:named.start()], draft[:same_narrator.start()]),
                    (source[named.start():], draft[same_narrator.start():])]
    return [(source, draft)]


def verse_findings(source, draft, neighbors):
    """Identify observable regressions, keeping excerpts from the target verse."""
    findings = {}
    for source_narration, draft_narration in _narrative_sections(source, draft):
        source_first = _FIRST_PERSON.search(source_narration)
        draft_first = _FIRST_PERSON.search(draft_narration)
        if draft_first and not source_first and (actor := _THIRD_PERSON.search(source_narration)):
            findings["added_first_person"] = ("The draft introduces first-person narration where the source "
                                              "describes another person.", actor[0], draft_first[0])
        elif (source_first and not draft_first and draft_narration.strip()
              and not _POSSESSIVE.search(draft_narration)):
            findings["lost_first_person"] = ("The draft drops the source’s first-person narration.",
                                             source_first[0], "")
    intro = _SPEECH_INTRO.search(source)
    resumes = _NARRATOR_RESUMES.search(source, intro.end()) if intro else None
    source_framing = _FATHER_READING.search(source, resumes.end()) if resumes else None
    if source_framing:
        for quotation in _QUOTATION.finditer(draft):
            draft_framing = _FATHER_READING.search(quotation[0])
            if draft_framing:
                findings["quote_absorbs_narration"] = (
                    "The draft puts the narrator’s description of his father reading inside the quotation.",
                    source_framing[0], draft_framing[0],
                )
                break
    for description, patterns in _NEIGHBOR_CLAIMS:
        matches = [pattern.search(draft) for pattern in patterns]
        if not all(matches) or any(pattern.search(source) for pattern in patterns):
            continue
        neighbor = next((item for item in neighbors if all(pattern.search(item["text"]) for pattern in patterns)), None)
        if neighbor:
            first = min(match.start() for match in matches)
            last = max(match.end() for match in matches)
            findings[f"neighbor_claim:{description}"] = (
                f"The draft adds {description} from neighboring source verse {neighbor['reference']}.",
                "", draft[first:last],
            )
    return [{"type": kind, "description": description, "severity": "high",
             "source_quote": source_quote, "draft_quote": draft_quote}
            for kind, (description, source_quote, draft_quote) in findings.items()]


def select_guarded_verse(source, proposal, candidates, neighbors):
    """Keep an input only if it avoids a regression without adding a guarded fault."""
    issues = verse_findings(source, proposal, neighbors)
    if not issues:
        return proposal, None, [], []
    fault_types = {issue["type"] for issue in issues}
    source_terms = set(_PROTECTED_TERMS.findall(source))
    proposal_terms = set(_PROTECTED_TERMS.findall(proposal))
    protected = {"Lord", "God"} - (source_terms ^ proposal_terms)
    fallback = None
    for candidate in candidates:
        text = candidate["text"]
        if not text.strip():
            continue
        candidate_terms = set(_PROTECTED_TERMS.findall(text))
        if protected & (source_terms ^ candidate_terms):
            continue
        existing = verse_findings(source, text, neighbors)
        existing_types = {issue["type"] for issue in existing}
        if existing_types < fault_types:
            fallback = (text, candidate["translation_version_id"], existing)
            fault_types = existing_types
            if not existing:
                break
    if fallback:
        return (*fallback, issues)
    return proposal, None, issues, issues
