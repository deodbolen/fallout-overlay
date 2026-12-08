"""Constrained personality decoration, not general semantic rewrite verification."""
from copy import deepcopy
from pathlib import Path
import re

_OPENINGS=('',"Well, here's what I can tell you!", "Let's keep those facts straight!", 'Your RobCo answer is ready!')
def _protected_answer(record):
    """Keep structured evidence and recognizable source facts on strict fallback.

    Source-only detection is conservative, not semantic verification. It never
    grades a conversational rewrite's vocabulary, punctuation or grammar.
    """
    if record.get('evidence')!=[]: return True
    source=record['text'].replace('\u2019',"'")
    if re.search(r"\b(?:no|not|never|cannot|can't|couldn't|didn't|don't|won't|unable|"
                 r"denied|denial|uncertain|unknown|maybe|perhaps|possibly|probably|"
                 r"failed|failure|succeeded|successful|completed|executed|created|updated|deleted|"
                 r"sent|saved|approved|authorized|warning|limitations?)\b",source,re.IGNORECASE): return True
    # Preserve identifiers, numeric fields, code, paths and machine records as
    # a whole; an unrestricted paraphrase cannot reliably protect these fields.
    return (any(char.isdigit() for char in source) or
            any(char in source for char in '`_{}[]<>=/\\') or
            re.search(r'\b[\w-]+\.[a-z]{2,}\b|\b\w+\s*:',source,re.IGNORECASE) is not None)


def factual_answer_record(text, request_id, stage_id, evidence):
    """Protect the whole completed answer and status evidence, not guessed facts.

    This is reasoning-model output, NOT independently verified world knowledge.
    Names/numbers/IDs/denials/uncertainty remain protected as exact original text.
    """
    if type(text) is not str or not text.strip() or len(text)>16384: raise ValueError
    return {'text':text,'request_id':request_id,'source_stage_id':stage_id,
            'evidence':deepcopy(evidence),'source':'reasoning_model','independently_fact_checked':False}


def personality_request(record):
    """Policy-only system instructions plus answer text, never orchestration data."""
    text=record['text']
    if type(text) is not str or not text.strip() or len(text)>16384: raise ValueError
    directive=Path(__file__).with_name('yes_man_policy_personality_prompt.txt').read_text(encoding='utf-8').strip()
    if not directive or len(directive)>16384: raise ValueError
    return {'messages':[{'role':'system','content':directive},
                         {'role':'user','content':text}],
            'tool_definitions':[]}


def checked_personality_output(text, record, *, low_risk=False, read_only_conversation=False):
    """Check natural-language presentation without asserting semantic equivalence.

    read_only_conversation/legacy low_risk are trusted APPLICATION capabilities,
    never inferred from model output or gateway acceptance. Nonempty bounded
    conversational output has no lexical/grammar/style matching requirements.
    Structured evidence and recognizable protected source facts stay on the
    strict path. Free prose is presentation only, not verified factual truth.

    Otherwise preserve the complete original answer verbatim, including commands and
    whitespace. Only a known non-factual opening separated by two newlines may
    be added. Arbitrary paraphrases cannot be verified by token/name heuristics
    and reject into the existing original-answer fallback. There is no JSON
    response protocol and no IDs or orchestration fields are sent to the model.
    """
    original=record['text']
    if type(low_risk) is not bool or type(read_only_conversation) is not bool: raise ValueError
    if type(text) is not str or not text.strip() or len(text)>32768: raise ValueError
    if any(not char.isprintable() and char not in '\n\t' for char in text) or '\ufffd' in text: raise ValueError
    if type(original) is not str or not original.strip() or len(original)>16384: raise ValueError
    if (read_only_conversation or low_risk) and not _protected_answer(record):
        # Reject structured/protocol output, not stylistic differences in prose.
        if text.lstrip().startswith(('{','[','```')): raise ValueError
        return text
    if any(text==((opening+'\n\n') if opening else '')+original for opening in _OPENINGS):
        return text
    raise ValueError('Policy personality factual integrity could not be established.')
