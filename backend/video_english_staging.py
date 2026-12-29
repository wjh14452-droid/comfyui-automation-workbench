"""Reuse checked English translations of exact locked visual text."""
import re

from .video_voice_profiles import source_staging


_CJK = re.compile(r'[\u3400-\u9fff]')


def apply(wire, translations):
    """Keep the Chinese source ledger and compiled speech untouched."""
    if not translations:
        return
    visual_only = (wire.get('segment') or {}).get('video_prompt_fields', {}).get('visual_source_staging', {})
    staging = []
    for _, actions in sorted(wire.get('source_actions', {}).items(), key=lambda entry: int(entry[0])):
        for action in actions:
            if not source_staging(action).strip():
                continue
            rendered = visual_only.get(action, translations.get(action))
            if not isinstance(rendered, str) or not rendered.strip() or _CJK.search(rendered):
                raise ValueError('本段的锁定动作缺少对应的英文画面说明。')
            staging.append(rendered.strip())
    wire['english_visual_staging'] = staging
    # Text-only characters use their locked appearance. Image-backed people
    # continue to derive dress and visible appearance from their own image.
    for person in wire.get('text_only_people', []):
        appearance = person.get('text_description')
        if appearance in translations and translations[appearance]:
            person['text_description'] = translations[appearance]

