"""Versioned fixed constraints shared by planning and video assembly."""
import re

def screen_actions(payload,segment):
    """Only in-world visuals explicitly anchored to this shot, never system speech."""
    panel=re.compile(r'面板|系统(?:界面|弹窗|光幕|倒计时)|\b(?:holographic panel|system interface)\b',re.I)
    units={u['paragraph_id']:u['text'].strip() for u in payload.get('source_units',())
           if u.get('kind')=='action' and not u.get('analysis_only') and panel.search(u.get('text') or '')}
    result={}
    for index,shot in enumerate(segment.get('shots',()),1):
        rows=[units[ref] for ref in dict.fromkeys(shot.get('source_paragraph_ids') or ()) if ref in units]
        if rows:result[str(index)]=rows
    return result

VERSION = 'R52_VIDEO_CONSTRAINTS_V2'
# The same three rules are used for planning, expansion and final rendering.
MOUTH_EXCEPTION = 'Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.'
MOUTH_AUTHORITY = ('Only the currently assigned visible speaker moves their lips for ordinary on-screen dialogue. During off-screen speech, narration or internal voice, every visible person keeps their mouth closed with no speaking movement. '
                   + MOUTH_EXCEPTION + ' The locked per-line mouth instructions override any conflicting visual prose.')
MOUTH_PLANNING = ('Keep mouth behavior consistent with the locked source voice category: only the visible ordinary speaker lip-syncs; listeners, off-screen speech, narration and internal thoughts have no speaking mouth movement. Preserve an explicitly scripted nonverbal mouth action without depicting speech. ')
MOUTH_EXPANSION = ('The caller applies exact shot-specific mouth behavior from the locked speech ledger. Do not describe speech-like lip movement in visual prose; preserve only source-required nonverbal mouth actions without depicting them as speech. ')
VISIBLE_SPEECH = 'The assigned visible speaker must visibly move their lips in sync with the exact words of their ordinary on-screen dialogue.'
SPEECH_OWNERSHIP = (
    VISIBLE_SPEECH + ' ' + MOUTH_AUTHORITY + ' A planned cut never transfers the voice to the visible person. '
    'Match each audible turn to the single recording bound to its actual speaker CHARACTER, including separate child and chibi identities. '
    'If unbound, describe a generated voice using that same identity\'s documented age and gender. Never borrow another identity\'s recording. '
    'Follow the locked dialogue timeline exactly: one audible speaker at a time, including off-screen speech and internal voices. '
    'Never add simultaneous speech, overlap, chorus, extra words or a new speaking turn from source prose or visual directions. '
    'Preserve every locked utterance, its speaker, addressee, order and start/end times. '
    'A listener or empty-scene cut does not change the speaker or restart the utterance.')
ORDERED_SPEECH_OWNERSHIP = SPEECH_OWNERSHIP.replace(
    'Follow the locked dialogue timeline exactly:', 'Follow the locked dialogue order:'
).replace('order and start/end times.', 'and order.')
MUSIC = 'No music of any kind.'
# Recognize the previous renderer's exact sentence only on legacy input.
PREVIOUS_MUSIC = ('No music of any kind, including device music, score, songs, singing, vocal humming, musical drones, stingers or decorative transition effects; do not recite excluded lyrics. Preserve ordinary dialogue and necessary source-grounded environmental and action sounds, including non-singing story actions and physical machine hum.')
OVERLAYS = ('No overlaid subtitles, captions, name cards, titles or other editorial text. Plot-required physical writing remains on its actual sign, document, phone or scene object. '
            'When the source shows a holographic system panel, keep the in-world display, its original labels, visibility and timing. A system voice alone has no visible avatar.')
PLANNING = ('Fixed video constraints (applied locally to the final prompt): ' + MUSIC + ' ' + OVERLAYS + ' Ordinary dialogue mentioning music or singing remains exact. Use raw synchronous location audio. Keep only natural ambience across shots. Describe each physical sound in the corresponding director_plan where its cause occurs. Preserve scripted dialogue and offscreen voices. The caller sets non_diegetic_music to N/A later.')
LEGACY_PLANNING = ('non_diegetic_music is exactly N/A. No music, device music, score, songs, singing, humming, drones, stingers or decorative effects; do not recite excluded lyrics, while ordinary dialogue mentioning music/singing remains exact. No subtitles, captions, name cards or editorial overlays; source-required physical writing stays on its real in-scene object.')

def apply(wire):
    """Add only our exact fixed clauses, safely repeatable without changing source text."""
    import copy
    result = copy.deepcopy(wire)
    instructions = result.get('execution_instructions', [])
    result['execution_instructions'] = [i for i in instructions if i not in (PREVIOUS_MUSIC, MUSIC, OVERLAYS)] + [MUSIC, OVERLAYS]
    return result
