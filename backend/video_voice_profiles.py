"""Project voice directions keyed by the frozen character identity."""
import re


PROJECT_SPEAKER_ACCENTS = {}
ACCENT_DIRECTIONS = {
    'sichuan_mandarin': 'speaking in natural Sichuan Mandarin with clearly regional pronunciation and intonation',
    'standard_mandarin': 'speaking in standard Mandarin Chinese',
    'cantonese': 'speaking in natural Cantonese with Cantonese pronunciation and rhythm',
    'guangxi_mandarin': 'speaking Mandarin with a natural Guangxi accent and regional intonation',
    'northeast_mandarin': 'speaking in natural Northeastern Mandarin with clearly regional pronunciation and intonation',
}
SICHUAN_MANDARIN = ACCENT_DIRECTIONS['sichuan_mandarin']
ACCENT_LABELS = {
    'reference': '跟随参考音频',
    'standard_mandarin': '普通话',
    'sichuan_mandarin': '四川口音',
    'cantonese': '粤语',
    'guangxi_mandarin': '广西口音',
    'northeast_mandarin': '东北口音',
}


def project_voice_accents(project):
    if project.get('source', {}).get('dialogue_language') == 'en':
        return {}
    accents = {**PROJECT_SPEAKER_ACCENTS.get(project['id'], {}), **project.get('character_accents', {})}
    return {speaker: accent for speaker, accent in accents.items() if accent in ACCENT_DIRECTIONS}


def audible_speakers(dialogue):
    return dict.fromkeys(line.get('_resolved_speaker_ref') or line.get('speaker_ref') for line in dialogue
                         if line.get('text') and line.get('delivery') != 'visual_only')


def segment_accents(project, dialogue, accents=None):
    accents = project_voice_accents(project) if accents is None else accents
    if not accents:
        return {}
    from .character_audio import binding_owner
    result = {}
    for speaker in audible_speakers(dialogue):
        owner = speaker if speaker in accents else binding_owner(project, speaker, accents)
        if owner in accents:
            result[speaker] = accents[owner]
    return result

_EPISODE_CARRYOVER = re.compile(
    r'^\s*(?:[（(]\s*(?:紧?接|续接)上一集\s*[）)]'
    r'|(?:紧?接|续接)上一集(?=[。.:：，,！!\s]|$))[。.:：，,！!\s]*')


def source_staging(text):
    """Remove an opening editorial cue, preserving any physical action after it."""
    return _EPISODE_CARRYOVER.sub('', text, count=1)
