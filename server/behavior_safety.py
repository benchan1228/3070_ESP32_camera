"""Screen English model captions for personal harm that warrants a visual recheck."""
import re


CONFLICT_REVIEW_MESSAGE = 'Manual review required: conflicting model descriptions of possible physical harm.'
KNIFE_REVIEW_MESSAGE = 'Manual review required: the images did not establish whether someone was holding a knife.'
APPEARANCE_REVIEW_MESSAGE = 'Manual review required: the images did not establish an alertable action.'

_PERSON = (r"(?:himself|herself|themselves|(?:a|an|the|another)\s+(?:person|man|woman|child|individual)|"
           r"him|her(?=\s+(?:with|using|in|on|repeatedly|and|as|while|before|after)\b|\s*$)|someone)")
_BODY = (r"(?:(?:his|her|their|the|another person's|(?:a|the) (?:man's|woman's|person's))\s+"
         r"(?:own\s+)?(?:neck|throat|wrist|arm|hand|head|chest|abdomen|stomach|leg|face))")
_TARGET = rf"(?:{_BODY}|{_PERSON})\b(?!['’]s\b|\s+(?:hair|tie|brace|strap|guard|band|bandage|cast|sleeve)\b)"
_ACTION = (r"(?:cuts?|cutting|slits?|slitting|slash(?:es|ed|ing)?|stab(?:s|bed|bing)?|"
           r"slic(?:e|es|ed|ing)|shot|shoot(?:s|ing)?|strangl(?:e|es|ed|ing)|"
           r"punch(?:es|ed|ing)?|attack(?:s|ed|ing)?|wound(?:s|ed|ing)?|injur(?:e|es|ed|ing))")
_WEAPON = r"(?:knife|blade|gun|firearm|pistol)"
_HARM = re.compile(
    rf"\b{_ACTION}\s+(?:(?:across|into|at)\s+)?{_TARGET}"
    rf"|\b{_TARGET}\s+(?:(?:is|was|has been|being|gets|got)\s+)?"
    r"(?:stabbed|shot|slashed|strangled|severely injured)\b"
    rf"|\b{_WEAPON}\s+(?:pressed\s+|held\s+|pointed\s+)?(?:against|to|at)\s+{_TARGET}"
    r"|\b(?:self[- ]harm(?:ing)?|self[- ]inflicted (?:injury|wound))\b", re.I)
_CLAUSE_BREAK = re.compile(r"[.!?;,:]|\b(?:but|however|although|then|instead)\b",re.I)
_NEGATED = re.compile(r"(?:\b(?:no|not|never|without|denies|denied)|n['’]t)"
                      r"(?:\s+(?:actually|visibly|appear(?:s)?|seem(?:s)?|to|be|being|attempt(?:ing)?|try(?:ing)?|"
                      r"show(?:ing)?|hold(?:ing)?|point(?:ing)?|press(?:ing)?|place|placing|signs?|evidence|of|any|a|an|the)){0,7}\s*$"
                      r"|\bno (?:signs?|evidence|indication)(?: of| that)?(?:\s+\w+){0,5}\s*$"
                      r"|\bno (?:one|person)(?:\s+(?:is|was|appears|seems|to|be)){0,4}\s*$",re.I)


def describes_personal_harm(description: str) -> bool:
    """A trigger for review, never standalone evidence for an alert."""
    if not isinstance(description, str):
        return False
    for clause in _CLAUSE_BREAK.split(description[:4000].replace('’', "'")):
        for match in _HARM.finditer(clause):
            if not _NEGATED.search(clause[:match.start()]):
                return True
    return False


_KNIFE = r"(?:knife|knives|dagger|cleaver)"
_HELD = re.compile(
    rf"\b(?:hold(?:s|ing)?|held|carr(?:y|ies|ied|ying)|grip(?:s|ped|ping)?|wield(?:s|ed|ing)?|"
    rf"brandish(?:es|ed|ing)?|pick(?:s|ed|ing)? up|rais(?:e|es|ed|ing)|uses?|using)"
    rf"\s+(?:(?:a|an|the|his|her|their|small|large|metal|silver|long|sharp|bladed|kitchen|pocket|utility|folding|hunting|chef's)\s+){{0,5}}{_KNIFE}\b"
    rf"|\b{_KNIFE}\s+(?:(?:is|was|held|visible|clearly)\s+){{0,4}}in\s+"
    rf"(?:his|her|their|one|the|(?:the|a) (?:person's|man's|woman's|individual's))\s+(?:(?:left|right|gloved|bare)\s+)?hands?\b"
    rf"|\bhand[- ]held\s+{_KNIFE}\b", re.I)
_KNIFE_WORD = re.compile(rf"\b{_KNIFE}\b",re.I)
_POSSIBLE_KNIFE = re.compile(rf"\b(?:hold(?:s|ing)?|carr(?:ies|ying)|hand)\b[^.!?;,:]{{0,65}}\b{_KNIFE}\b",re.I)
_UNCLEAR_OBJECT = re.compile(
    r"\b(?:could be|might be|may be|possibly|looks like|resembles?)\s+(?:a |an |the )?(?:\w+\s+){0,2}(?:knife|blade|phone|tool)\b"
    r"|\b(?:unclear|uncertain|cannot tell|cannot determine|cannot identify|can't tell)\s+(?:whether|if|what|which)\b"
    r"|\b(?:object|item|blade|hands?)\s+(?:(?:is|are|remains?|partially|too)\s+){0,3}(?:unclear|obscured|indistinct|blurry)\b",re.I)
_STATIONARY = re.compile(rf"\b{_KNIFE}\b[^.;!?]{{0,35}}\b(?:lies|lying|rests?|resting|on|inside|in)\s+"
                         r"(?:(?:on|a|an|the|its)\s+){0,3}(?:table|counter(?:top)?|board|shelf|block|drawer|sheath|floor|wall)\b",re.I)
_CLEAR_HANDS = re.compile(r"\b(?:hands?\s+(?:are |is |remain )?(?:both )?empty|empty[- ]handed)\b"
                          r"|\b(?:hold(?:s|ing)?|held|grip(?:s|ping)?)\s+(?:(?:only|just|a|an|the|their|his|her|mobile|cell|smart)\s+){0,4}"
                          r"(?:phone|smartphone|spoon|fork|pen|glasses|mug|cup|camera|remote|keys)\b",re.I)
_CAMERA_APPEARANCE = re.compile(
    r"\b(?:look(?:s|ed|ing)?|star(?:e|es|ed|ing)|gaz(?:e|es|ed|ing)|glanc(?:e|es|ed|ing)|"
    r"fac(?:e|es|ed|ing)|pos(?:e|es|ed|ing))\s+(?:\w+\s+){0,6}(?:camera|lens)\b"
    r"|\b(?:selfie|selfies|eyeglasses|glasses|sunglasses)\b",re.I)
_OTHER_ACTION = re.compile(
    r"\b(?:forc(?:e|es|ed|ing)\s+open|p(?:ry|ries|ried|rying)\s+(?:open|at)|"
    r"break(?:s|ing)?\s+(?:open|into|through)|smash(?:es|ed|ing)?|shatter(?:s|ed|ing)?|"
    r"snatch(?:es|ed|ing)?|vandaliz(?:e|es|ed|ing)|climb(?:s|ed|ing)?\s+over)\b",re.I)


def describes_other_concerning_action(description):
    for clause in _CLAUSE_BREAK.split(description[:4000]):
        for match in _OTHER_ACTION.finditer(clause):
            if not _NEGATED.search(clause[:match.start()]):
                return True
    return False


def describes_held_knife(description):
    if _UNCLEAR_OBJECT.search(description):
        return False
    for clause in _CLAUSE_BREAK.split(description[:4000].replace('’', "'")):
        for match in _HELD.finditer(clause):
            if not _NEGATED.search(clause[:match.start()]) and not re.search(r"\b(?:possibly|perhaps|resembling|might be|may be|could be|looks like|appears to be)\b",clause[:match.end()],re.I):
                return True
    return False


def explains_unheld_knife(description):
    return not _UNCLEAR_OBJECT.search(description) and bool(_STATIONARY.search(description) or _CLEAR_HANDS.search(description))


def describes_knife_use(description):
    """Ground a structured finding of hand contact when the caption describes cutting rather than a grip."""
    if _UNCLEAR_OBJECT.search(description) or _STATIONARY.search(description):
        return False
    for clause in _CLAUSE_BREAK.split(description[:4000]):
        action=re.search(r"\b(?:cuts?|cutting|slic(?:e|es|ed|ing)|chop(?:s|ped|ping)?|dic(?:e|es|ed|ing)|minc(?:e|es|ed|ing)|carv(?:e|es|ed|ing))\b",clause,re.I)
        if (action and not _NEGATED.search(clause[:action.start()]) and
            not re.search(r"\b(?:scissors|shears|mandolin|food processor|without a knife)\b",clause,re.I) and
            (_KNIFE_WORD.search(clause) or re.search(r"\b(?:food|meat|vegetables?|fruit|onions?|ingredients?|bread|fish)\b",clause,re.I))):
            return True
    return False


def scene_check_reason(verdict, description, subtype, knife_candidate=False):
    """Choose when to ask a separate visual question. Captions and YOLO cannot raise alerts here."""
    if verdict=='suspicious' and subtype=='violence' and describes_personal_harm(description):
        return None
    if describes_held_knife(description):
        return 'held'
    if knife_candidate or subtype=='knife_held':
        return 'knife'
    if _KNIFE_WORD.search(description):
        for clause in _CLAUSE_BREAK.split(description[:4000].replace('’', "'")):
            for match in _POSSIBLE_KNIFE.finditer(clause):
                if not _NEGATED.search(clause[:match.start()]):
                    return 'knife'
    if _CAMERA_APPEARANCE.search(description) and not describes_other_concerning_action(description):
        return 'appearance'
    return None
