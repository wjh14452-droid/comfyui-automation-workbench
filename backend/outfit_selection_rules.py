"""Shared model instructions; no local inference of story clothing or phase."""
SOURCE_SCENE_LOOK = 'SOURCE_SCENE'

LOCKED_SELECTION = (
    '服装选择统一优先级：原文明示服装 → 已锁定的剧情阶段造型 → 连续场景沿用 → 无明确阶段要求时复用日常装。'
    '已锁定的剧情阶段造型指原稿确立的身份形态和事件专用装。daily_look_defaults只用于独立的当下日常场，'
    '跨集、反打、切回、移动和跨过阶段首集都不能打断同一事件中的穿着。旧项目缺少默认边界时按剧情和有效范围选，不能按集数平均切换。'
    '连续戏每人沿用同一个LOOK，有明确换装、变身、闪回或前后状态时才按原文先后列出多个LOOK并在presence_rule写清转折段落。'
    '同场穿脱外套等单层变化属于该人物的临时穿着状态，沿用原LOOK；换场依据新场原稿和锁定造型。'
    '已明确的新着装沿用到连续剧情后续场次。对白中的评价和称呼照录，服装依据来自场面动作与已锁定造型。'
    '造型适用范围结合phases、start_event、end_event、special_trigger及原文判断，episode_ids漏列不单独构成缺项。'
    'SOURCE_SCENE按原文着装证据和明确的连续穿着使用。原文明示同款时跨场复用同一编号，适用范围可有间隔。'
    '旧照片、屏幕复现或闪回专用造型只用于相应时空，当前时空按自身着装证据选择。'
    '本人没有任何可用编号，或尚有额度且确需新增独立造型时，才记录MISSING_LOOK及本场原文依据。'
)

LOCKED_EXPANSION = (
    ' Preserve the exact locked person-to-LOOK binding in each shot, including its story-phase outfit. '
    'Do not swap an early, middle, late, wedding or banquet LOOK because another image belongs to the same person. '
    'Do not choose clothes again during expansion; a conflicting locked plan requires upstream correction, not a silent image substitution. '
    'Clothing and phase labels are visual metadata only, never speech.'
)
