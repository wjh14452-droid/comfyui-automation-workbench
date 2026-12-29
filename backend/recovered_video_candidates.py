"""Read-only recovery candidates, independent of generation, approval and export."""
def for_episode(store, project_id, episode_id):
    if not episode_id:
        return []
    with store.read_context():
        db = store.connection
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovered_video_candidates'").fetchone():
            return []
        rows = db.execute("""SELECT source_job, sha256, segment_id
            FROM recovered_video_candidates WHERE project_id=? AND episode_id=?
            ORDER BY segment_id,source_job,sha256""", (project_id, episode_id)).fetchall()
    items = []
    for source, digest, segment in rows:
        relative = f'media/recovered/{source}/{digest}.mp4'
        output = {'relative_path': relative, 'sha256': digest, 'mime_type': 'video/mp4',
                  'url': '/api/workbench/media/files/' + relative, 'recovered_from_job_id': source}
        items.append({'id': f'{source}-{digest}', 'episode_id': episode_id, 'segment_id': segment,
                      'url': output['url'], 'output': output})
    return items
