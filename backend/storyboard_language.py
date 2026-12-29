"""Target-language overlays scoped to a single confirmed production episode."""
from . import native
from . import dialogue_translation


def source_episode(project, episode_id):
    return next((ep for ep in project.get('episodes', []) if ep['id'] == episode_id), None)


def language(project):
    return project.get('source', {}).get('dialogue_language')


def effective(project, episode_id):
    row = project.get('storyboard_dialogue_translations', {}).get(episode_id)
    episode = source_episode(project, episode_id)
    if (row and episode and row['source_sha256'] == native.digest(episode['text'])
            and row['language'] == language(project)):
        return row
    return None


def prepare(project, episode_id, projection_policy):
    target = language(project)
    if (project.get('source', {}).get('source_kind') != 'production_draft'
            or target not in ('zh', 'en')
            or effective(project, episode_id)
            or project.get('restricted_effective_episodes', {}).get(episode_id)):
        return None
    episode = source_episode(project, episode_id)
    if not episode:
        return None
    text = episode['text']
    source_hash = native.digest(text)
    staged = project.get('storyboard_dialogue_staging', {}).get(episode_id)
    if staged and staged['source_episode_sha256'] == source_hash and staged['target_language'] == target:
        return staged
    structure = native.structure(text, projection_policy)
    lineage = [{'source_line_id': b['id'], 'start': b['start'], 'end': b['end']} for b in structure['blocks']]
    state = dialogue_translation.prepare({'text': text}, {'draft_text': text, 'production_lineage': lineage},
                                         target, projection_policy, only_mismatch=True)
    if state:
        state['source_episode_sha256'] = source_hash
    return state


def current(project, episode_id, state):
    episode = source_episode(project, episode_id)
    staged = project.get('storyboard_dialogue_staging', {}).get(episode_id)
    if staged and staged['basis_sha256'] == state['basis_sha256']:
        if staged['completed'] != state['completed']:
            return False
    elif state['completed']:
        return False
    return bool(episode and state['source_episode_sha256'] == native.digest(episode['text'])
                and state['target_language'] == language(project) and not effective(project, episode_id))


def publish(project, episode_id, state, translations, job_id):
    candidate = dialogue_translation.apply(state, translations, job_id)
    if candidate is None:
        project.setdefault('storyboard_dialogue_staging', {})[episode_id] = state
        return False
    text = candidate['draft_text']
    episode = source_episode(project, episode_id)
    policy = state['projection_policy']
    original = native.structure(episode['text'], policy)['blocks']
    revised = native.structure(text, policy)['blocks']
    def freeze(rows):
        return [(b['id'], b['kind'], [(t['speaker'], t['voice_mode']) for t in b.get('source_utterances', [])])
                for b in rows]
    if freeze(original) != freeze(revised):
        raise ValueError('补译改变了段落、对白说话人或发声方式。')
    records = candidate['dialogue_translation']['records']
    ranges = {(b['start'] + t['start'], b['start'] + t['end'])
              for b in revised for t in b.get('source_utterances', [])}
    if any((r['translated_start'], r['translated_end']) not in ranges for r in records):
        raise ValueError('补译后无法按原段落识别对白。')
    project.get('storyboard_dialogue_staging', {}).pop(episode_id, None)
    project.setdefault('storyboard_dialogue_translations', {})[episode_id] = {
        'source_sha256': state['source_episode_sha256'], 'effective_text': text,
        'language': state['target_language'], 'records': records,
        'translation_sha256': native.digest(text),
    }
    return True
