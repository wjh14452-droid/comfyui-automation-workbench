"""Shared prerequisites and episode view of the project Agent's series-wide decisions."""
if __package__:
    from . import series_cast, series_review, series_catalog
else:
    import series_cast
    import series_review
    import series_catalog


def stage_issue(stage, project, connect, episode_id=None):
    if stage=="analysis":
        return None if project.get("draft",{}).get("confirmed") and project.get("episodes") else "请先确认项目原稿并识别集数。"
    if not series_cast.status(project, connect)["ready"]:
        return "请先读完本项目全部原稿，完成并保存全剧角色表。"
    if not series_catalog.status(project)["ready"]:
        return "先整理完整的全剧人物、造型、场景和道具清单。"
    if stage in ("storyboard","video_prompts"):
        review=series_review.status(project,connect)
        if not review["passed"] and (not episode_id or episode_id in review.get("missing_stage_receipts",{})
                or review.get("episode_reviews",{}).get(episode_id,{}).get("status")!="passed"
                or episode_id in review.get("issues_by_episode",{})):
            return "先把本集的人物、造型、场景和道具核对好，再排分镜。"
    return None


def next_work(episodes,catalog,review):
    """Select the earliest incomplete phase from native receipts in script order."""
    for eid,ep in episodes.items():
        if any(r["stage"]=="analysis" and not r["ok"] for r in ep["receipts"]):
            return eid,"analysis"
    if not catalog["ready"]:
        return None,"catalog"
    for eid,ep in episodes.items():
        if any(r["stage"]=="relationships" and not r["ok"] for r in ep["receipts"]):
            return eid,"relationships"
        if eid in review.get("pending_episodes",[]):
            return eid,"review"
        if ep["board_stale"] or any(r["stage"]=="storyboard" and not r["ok"] for r in ep["receipts"]):
            return eid,"storyboard"
    return None,None


def episode_cast(project, connect, episode_id):
    roster = series_cast.roster(project, connect)
    cast = []
    for person in roster.get("characters", []):
        sources = [entry for entry in person.get("evidence", []) if entry.get("episode_id") == episode_id]
        if sources:
            row = {key: person.get(key) for key in (
                "character_id", "name", "identity", "aliases", "grade", "grade_reason", "uncertainty")}
            row["evidence"] = sources
            cast.append(row)
    return cast
