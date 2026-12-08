"""Constrained personality decoration, not general semantic rewrite verification."""
from copy import deepcopy
from pathlib import Path
import re

_OPENINGS=('',"Well, here's what I can tell you!", "Let's keep those facts straight!", 'Your RobCo answer is ready!')
def _social_text(text):
    """Bounded conversational shape plus conservative risk-marker rejection.

    This never grants low-risk classification; the application supplies that
    separately. It is not a vocabulary allowlist or a semantic safety proof.
    Operational/status text, identifiers, instructions and uncertain/negative
    source content remain on the strict factual path. No text is repaired.
    """
    if len(text)>2048 or len(text.splitlines())>4: return False
    normalized=text.replace('\u2019',"'").casefold()
    if any(not char.isprintable() and char!='\n' for char in normalized): return False
    if '\ufffd' in normalized or any(char.isdigit() for char in normalized): return False
    # This application's greeting classifier is English-only. Do not attempt
    # to classify untranslated action claims or homoglyph-obfuscated words.
    if any(char.isalpha() and not char.isascii() for char in normalized): return False
    if normalized.lstrip().startswith(('"',"'")): return False
    # No code/markup, paths, addresses, key/value records or credential syntax.
    if any(char in normalized for char in '`_{}[]<>|;=$@\\/:#*'): return False
    if re.search(r'\b[\w-]+\.[a-z]{2,}\b',normalized): return False
    words=re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?",normalized)
    if not words or len(words)>160 or any(len(word)>24 for word in words): return False
    if re.search(r'\b(?:token|secret|password|credential\w*|authorization|bearer|jwt|private\s+key|'
                 r'mcp|api|tool\w*|server\w*|endpoint\w*|database\w*|file\w*|command\w*|'
                 r'playlist\w*|profile\w*|series|episode\w*|account\w*|permission\w*)\b',normalized): return False
    if re.search(r'\b(?:creat\w*|delet\w*|updat\w*|remov\w*|modif\w*|execut\w*|'
                 r'install\w*|configur\w*|upload\w*|download\w*|retriev\w*|connect\w*|'
                 r'discover\w*|search\w*|approv\w*|authoriz\w*|denied|denial|'
                 r'completed?|succeed\w*|success\w*|failed?|failure|saved?|sent|wrote|written|'
                 r'ran|checked|verified|found|fetched|processed|finished|done|handled|resolved|fixed)\b',normalized): return False
    # Do not conceal denial/uncertainty or introduce actionable instructions.
    if re.search(r"\b(?:no|not|never|cannot|can't|couldn't|didn't|don't|won't|unable|uncertain|"
                 r"unknown|maybe|perhaps|possibly|probably|warning|limited|limitation\w*)\b",normalized): return False
    if re.search(r"\b(?:you\s+(?:should|must|need\s+to)|(?:i|we)(?:'ve|\s+have|\s+already|\s+just|\s+will|'ll))\b",normalized): return False
    if re.search(r'\b(?:i|we)\s+[a-z]+(?:ed|en)\b',normalized): return False
    if re.search(r'(?:^|[.!?]\s+|\n)\s*(?:please\s+)?(?:run|execute|type|enter|click|open|close|'
                 r'go|visit|copy|paste|press|use|call|send|create|delete|set|enable|disable|log\s+in|sign\s+in)\b',normalized): return False
    return True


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


def checked_personality_output(text, record, *, low_risk=False):
    """Check natural-language presentation without asserting semantic equivalence.

    low_risk is trusted APPLICATION classification, never inferred from model
    output. Only that scope may accept different natural-language wording when
    both source and rewrite pass bounded conversational safety checks and
    retain known character names. Nonempty operation evidence disallows it.
    This is a bounded presentation rule, not semantic-equivalence verification.

    Otherwise preserve the complete original answer verbatim, including commands and
    whitespace. Only a known non-factual opening separated by two newlines may
    be added. Arbitrary paraphrases cannot be verified by token/name heuristics
    and reject into the existing original-answer fallback. There is no JSON
    response protocol and no IDs or orchestration fields are sent to the model.
    """
    original=record['text']
    if type(low_risk) is not bool: raise ValueError
    if type(text) is not str or not text.strip() or len(text)>32768: raise ValueError
    if any(not char.isprintable() and char not in '\n\t' for char in text) or '\ufffd' in text: raise ValueError
    if type(original) is not str or not original.strip() or len(original)>16384: raise ValueError
    if low_risk and record.get('evidence')==[] and _social_text(original) and _social_text(text):
        # Social modal wording is presentation, not operational evidence in
        # this application-classified, risk-checked greeting scope.
        protected=(r'\byes[\s-]+man\b',r'\brobco\b')
        if all(len(re.findall(field,original,re.IGNORECASE))==len(re.findall(field,text,re.IGNORECASE)) for field in protected):
            return text
    if any(text==((opening+'\n\n') if opening else '')+original for opening in _OPENINGS):
        return text
    raise ValueError('Policy personality factual integrity could not be established.')
