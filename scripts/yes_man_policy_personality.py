"""Constrained personality decoration, not general semantic rewrite verification."""
from copy import deepcopy
from pathlib import Path
import re

_OPENINGS=('',"Well, here's what I can tell you!", "Let's keep those facts straight!", 'Your RobCo answer is ready!')
_SOCIAL_WORDS=frozenset("""hello hi hey greetings welcome back oh well there thanks thank you
you're welcome i'm i am yes man your friendly cheerful enthusiastic helpful happy glad delighted
robco style terminal assistant here and always to help assist how can may what would could
like me do for today this a an the it it's is that's great wonderful lovely nice good
morning afternoon evening day pleasure meet see again feeling feeling's fine very quite
ready at service absolutely sure of course just with we let's shall all right doing
my name little bit eager upbeat things going""".split())


def _social_text(text):
    """Closed social vocabulary, not an action/status keyword blacklist.

    No numbers, commands, tool names, arbitrary identifiers, negation or operation
    status vocabulary is admitted. Unknown wording falls back conservatively.
    """
    if len(text)>2048: return False
    normalized=text.replace('\u2019',"'").casefold()
    if re.fullmatch(r"[a-z\s.,!?'\-]+",normalized) is None: return False
    if any(not char.isprintable() and char!='\n' for char in normalized): return False
    words=re.findall(r"[a-z]+(?:'[a-z]+)?",normalized)
    return bool(words) and len(words)<=160 and set(words)<=_SOCIAL_WORDS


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
    both source and rewrite fit a closed non-operational social vocabulary and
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
    if type(original) is not str or not original.strip() or len(original)>16384: raise ValueError
    if low_risk and record.get('evidence')==[] and _social_text(original) and _social_text(text):
        protected=(r'\byes[\s-]+man\b',r'\brobco\b',
                   *(r'\b'+word+r'\b' for word in ('can','may','could','would','shall','always','sure','absolutely')))
        if all(len(re.findall(field,original,re.IGNORECASE))==len(re.findall(field,text,re.IGNORECASE)) for field in protected):
            return text
    if any(text==((opening+'\n\n') if opening else '')+original for opening in _OPENINGS):
        return text
    raise ValueError('Policy personality factual integrity could not be established.')
