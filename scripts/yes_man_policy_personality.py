"""Policy presentation prose; authoritative reasoning/evidence remain separate."""
from copy import deepcopy
from pathlib import Path
import json

def factual_answer_record(text, request_id, stage_id, evidence):
    """Protect the whole completed answer and status evidence, not guessed facts.

    This is reasoning-model output, NOT independently verified world knowledge.
    The exact original text and evidence remain independently available for inspection.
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
    """Accept bounded prose for display; never certify factual equivalence.

    The authoritative answer/evidence record is untouched. A rewrite is only
    presentation and cannot authorize tools or update execution status. Legacy
    classification flags remain accepted for caller compatibility.
    """
    original=record['text']
    if type(low_risk) is not bool or type(read_only_conversation) is not bool: raise ValueError
    if type(text) is not str or not text.strip() or len(text)>32768: raise ValueError
    if any(not char.isprintable() and char not in '\n\t' for char in text) or '\ufffd' in text: raise ValueError
    if type(original) is not str or not original.strip() or len(original)>16384: raise ValueError
    try: structured=json.loads(text)
    except (ValueError,RecursionError): structured=None
    if type(structured) in (dict,list): raise ValueError('Personality must return prose.')
    return text
