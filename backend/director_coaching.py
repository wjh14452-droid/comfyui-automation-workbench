"""Direction for first-pass and permitted visual repairs. No extra round trip."""
import re

# Runs inside a single director call. Duration suggestions are for the director,
# not acceptance criteria. Keep this line usable by current_framing_rules().
ACTION_PLANNING = (
    '先按现场能演出的时间排戏，再定切点：逐句按情绪和自然语速给台词留足时间，另计必须在发声前后发生的动作、位移、接触和结果显现。'
    '同一时间能看到的动作与台词可并行，串行动作累计用时。一次转头约半秒到一秒半，起身走近或交接常需两三秒，'
    '多人连续互动常需三至六秒或更多，按原稿具体节奏调整，不作硬限。'
    '每镜围绕一个观众必须看清的变化，相关小动作连起来演。先决定起点、施动者和对象、看得见的过程、落点，再选景别与运镜。'
    '先试同框表现并发反应或移动切点，十秒仍放不下时从自然动作落点分到相邻段，保持每段2–4镜，'
    '连同依赖动作的台词一起按原序安排。切走前让关键动作落地；动作中切镜时对准同一运动阶段，下一镜接着演。'
    '落点只取本段实际演到的位置，未发生的事不能提前写进末态。开拍站位必须给接下来的移动留下空间。'
    '先确保观众静音也能看懂，再检查声音落在对应动作。无需输出推算或额外字段。'
)
# Persist the chosen edition only on newly commissioned expansions. Existing
# prompts, queued requests, reference fingerprints and manual jobs keep theirs.
DIRECTION_POLICY = 'continuous_performance_v1'
CADENCE = ('Start on action. Deliver complete phrases at a natural pace across cuts. '
           'No added waits; keep scripted beats and each actor’s emotion until its cue changes.')


def compact_execution(wire):
    fields = (wire.get('segment') or {}).get('video_prompt_fields') or {}
    return fields.get('direction_policy') == DIRECTION_POLICY and fields.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V3'


EXPANSION = (
    'Stage one readable change per shot with its related steps. Write compact visible verbs in temporal order, '
    'naming who acts, who responds and where the change lands. Keep the planned camera path and blocking. '
    'Carry the prior contact, position or possession into the next view without restarting it. '
    'A start or end state describes a boundary, never permission to import a later action or an extra actor. '
    'Separate sequential actions from simultaneous ones; respect whether the line precedes, accompanies or follows the action. '
    'Write brief, playable English clauses. Lead with the active subject and a concrete verb. Preserve every locked action, cause, timing and result. '
    'For a continuing opening state the landmark, relative depth and eyeline actually needed for this view, then continue from the last physical result. '
    'Track each visible person’s own expression and tension until the scripted change. Preserve which hand holds what, quantity, visible stains and cleared surfaces. '
    'Keep foreground shoulders clear of the face and hand contact. Follow the planned reverse or change of scale. '
    'Use concise phrasing without repeating camera labels, dialogue, reference descriptions, global rules or technical commentary.'
)

# A single short analogy selected from action-only material. Never match names
# or words a speaker says. This is not a parser, gate or substitute for staging.
_EXAMPLES = (
    (r'扭打|厮打|扑倒|推搡|扇在|一记耳光|薅住|格挡|抓住.{0,6}手腕|揪住|挣扎|搏斗|\b(?:grappl\w*|struggl\w*|scuffl\w*|shov\w*|punch\w*)\b',
     '冲突戏看清谁先动、谁被影响。短促的接触与即时反应用一个有空间的同侧双人镜头，保留手位与受力方向；'
     '争执双方可同时有反应。失衡时跟住重心直到落地，先拍到结果再切旁观者。避免把推拒拍成相拥。'),
    (r'递给|交给|接稳|交接|交到|递到|抢走|夺回|接过|\b(?:hands? over|hands? .*? to|passes|takes from)\b',
     '交接可从原持有人手部开始，同框看接收者接稳再看前者松手，下一镜物件留在接收者手中，人物反应承接结果。'),
    (r'打翻|碎裂|打碎|摔碎|倾倒|坍塌|倒塌|滑落|坠落|洒落|跌落|\b(?:shatters?|spills?|topples?|collapses?)\b',
     '连锁变化先交代动因和距离，用一个方向的跟移留住运动过程，结果细节落定后再接发现者的视线，给后续事件单独的时间。'),
    (r'追赶|冲出|冲向|追上|奔跑|跑出|追逐|冲进|\b(?:runs? out|rushes|chases?|sprints?)\b',
     '追逐以门口、转角等已有地标交代双方距离。用侧向跟拍看清移动方向，越过地标再交代落点；途中切镜延续出入画方向。'),
    (r'屏幕|显示|短信|信封|特写|字迹|字条|照片|通知书|\b(?:screen|phone|notice|message|photo)\b',
     '揭示信息可先给物件细节，让信息在原载体上可读，再按人物视线连接知情反应。看到的文字不自动成为台词。'),
)


def example(payload):
    values = ' '.join(s for parts in (payload.get('required_action_clauses') or {}).values() for s in parts)
    cue = next((note for pattern,note in _EXAMPLES if re.search(pattern,values,re.I)), '')
    if not cue and payload.get('required_dialogue'):
        cue = '对话用说话人的动作或听者接收到新信息的反应推动切镜。声音可跨切点，反应镜只给有原文依据的表演。'
    return '取景方法示例，只借用适合本集的方法，剧情人物物件完全按原稿。'+cue if cue else ''
