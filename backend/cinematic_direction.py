"""Versioned, source-only directing notes. No state, timing or cast mutations."""
import re

KEY = 'cinematic_direction'
VERSION = 'R52_playable_shots_v4'


def enabled(record):
    return record.get(KEY) == VERSION


# Only action clauses select examples. Never interpolate user text into instructions.
_CUES = (
    (r'递给|交给|接稳|接过|捧|抢走|夺回|松手|交接|\b(?:hands? over|passes|takes from|releases?)\b',
     '交接同框错开手位，看清接方托住承重再松手；物件只有原定数量，换手有过程。'),
    (r'扭打|扇在|耳光|薅|格挡|揪|折腕|扣住|挣扎|推[搡开倒]|扑倒|踹|撞|拉扯|抱起|搏斗|\b(?:grappl\w*|struggl\w*|scuffl\w*|shov\w*|punch\w*|kicks?)\b',
     '接触戏用双方重心和抵抗方向交代力的传递，借位动作保留安全间距与遮挡，受方在视觉接触一刻反应，推拒勿演成拥抱。'),
    (r'奔|追[逐赶上]|冲[向出进]|跑|急停|疾驰|行驶|驾车|骑马|漂移|冲走|飞退|\b(?:runs?|rushes|chases?|sprints?|drives?|gallops?)\b',
     '位移以地标和出入画方向连续定位，急停演出制动与余势。平行跟移才让静止近景反向掠得快、远景慢，正跟看透视变化，固定机位让人越过地标。'),
    (r'打翻|碎裂|打碎|摔|倾倒|坍塌|倒塌|滑落|坠|洒落|跌|脱手|散落|失衡|\b(?:shatters?|spills?|falls?|drops?|collapses?)\b',
     '失衡或抛落从失去支撑接运动轨迹，再到着地反馈；切镜保持速度方向与散落位置，别让离手物回弹到手上。'),
    (r'风雨|暴雨|淋湿|大风|逆风|泥泞|湿滑|水中|洪水|落水|水流|严寒|酷热|狭窄|\b(?:flood|rain|mud|current|wind|slippery)\b',
     '仅按现场条件选一个可见反馈，如湿衣阻步、水流带动身体相对河岸漂移、狭处侧身让路；光源和湿润反光服从现场。'),
    (r'门把|推门|开门|关门|拉开门|\b(?:doorknob|opens? the door)\b',
     '开关门看手与门边相接、门扇方向及通行空隙，按原稿停在触碰或开合的实际阶段。'),
    (r'屏幕|显示|短信|信封|字迹|字条|照片|通知书|\b(?:screen|phone|notice|message|photo)\b',
     '信息揭示让原载体可读，再接视线与知情变化；屏幕文字不变成台词。'),
    (r'怒|厌恶|皱眉|惊|怔|笑|哭|泪|愣|恐|错愕|迟疑|\b(?:shock\w*|smiles?|frowns?|flinch\w*)\b',
     '情绪转折从触发点到克制或爆发，选一两个能看见的细节，如视线先停、笑意才收；不统一加颤抖、抽泣、喘息。'),
)
CUES = tuple((re.compile(pattern, re.I), note) for pattern, note in _CUES)

CHAIN = ('同一因果动作先把出力、受力位移和首次落点排在同段，接触时双方同步反应，镜头留足退路。'
         '动作结束才能收势；下一段从已经改变的站位与持物状态继续，不再展示起脚或冲击。'
         '若原稿或固定段界确实要求在运动中切，接下一运动阶段，不能先停稳再起步。')
LIGHT = ('同场先定光源相对固定物的位置、脸部受光侧、暗部层次和冷暖关系。end_state.lighting 写清这套布光，'
         '独立起镜也在首句重述上段同场光源相对固定物的位置与肤色明暗；换景别仍沿用同一现场光源、曝光和白平衡，光向按真实机位换算。场景图仅定结构，不带入不同日夜。'
         '禁止无依据亮暗突变或换色；剧情换灯、转场与时间跳跃按原文重设。')
ACTING = ('每次动作只发生一次。按刺激、重心转移、最小反应、余势停稳排演；手靠近与碰到严格分开。'
          '人物静听时让目光有落点，保持头颈和肩线稳定，避免歪头、点头循环和反复咧嘴。'
          '长对白在意群、信息到达或动作落点切镜，交替使用关系中景、同轴过肩、近景反应和有依据的手部细节。'
          '同一人跨镜原声连续，切到听者不抢口型；不因切镜重起话头。相邻镜有新信息才换构图，已锁切点内不加暗切。')
BRIEF = LIGHT + ACTING + CHAIN + """导演复核，只在适用镜头落实，不输出检查表。原稿动作、人物、对白顺序和已锁切点优先；每镜围绕一个变化，按可用秒数分清串行与同演，留出发力、反应和落点。未锁时把过密动作按自然落点拆开，已锁时用同框和连贯调度，不能跳步、加速念词或移走剧情。
先定观众要看清的证据，再选机位。按画幅给运动留空间，关系可用中广角，细微反应可用中长焦，隔景观察可用长焦压缩；仅在透视影响叙事时说明焦段效果。景别决定可见表演：全景用姿态重心，中景用手势与视线，局部只写框内变化。情绪随触发改变，呼吸和停顿服从原稿与台词。
参考图分管身份服装、地点和物件，现场光色与材质变化沿用已知条件。遮挡、局部和画外不改变归属；再入画接回同侧、数量与状态，不拉宽构图硬塞资产。切前复核动作相位、轴线、道具、声源与反应时点，只对本镜最大风险写一句具体正向约束。"""


_FORCE = re.compile(r'踢|踹|猛推|推倒|撞击|击飞|扔出|甩出|掀翻|绊倒|\b(?:kicks?|shoves?|throws?|hits?)\b',re.I)
_RESULT = re.compile(r'倒飞|飞出|飞退|后退|踉跄|失衡|撞到|撞上|撞在|跌坐|摔倒|摔落|滑落|落地|\b(?:reels?|staggers?|falls?|lands?|stumbles?)\b',re.I)


def kinetic_boundaries(payload, beats):
    """Prefer an unbroken impulse. Do not join across dialogue, a new scene or a cut in time."""
    actions=payload.get('required_action_clauses') or {}
    def material(pid):
        parts=actions.get(pid, ())
        return ''.join(v for v in parts if isinstance(v,str)) if isinstance(parts,(list,tuple)) else ''
    out=set()
    for at,(a,b) in enumerate(zip(beats,beats[1:]),1):
        if not a[1] or a[1]!=b[1] or a[2] or b[2]:
            continue
        if _FORCE.search(material(a[0])) and _RESULT.search(material(b[0])):
            out.add(at)
    return out


def opening_instruction(system):
    return system.replace('新排各段 opening_frame_mode 用 independent，不依赖尾帧。',
        '独立换机位、换场、时间跳转用 independent；相邻段同场同时、同景别、同人物、同轴且构图相容的连续动作可选 previous_tail。'
        '独立首镜延续前段现场光源和动作结果，禁止回演已完成动作。').replace(
        'For new automatic plans use opening_frame_mode independent.',
        'Use independent for a new view. Only a matched continuous opening in the same setting, time, cast and scale may use previous_tail.')


def movement_loads(payload):
    """Soft schedule weights for multi-phase action paragraphs, not speech length."""
    result = {}
    for pid, parts in (payload.get('required_action_clauses') or {}).items():
        if not isinstance(parts, (list, tuple)):
            continue
        text = ' '.join(part for part in parts if isinstance(part, str))
        kinds = sum(bool(rex.search(text)) for rex, _ in CUES[:6])
        if kinds and (kinds > 1 or len(parts) >= 3):
            result[pid] = min(3, kinds - 1 + max(0, len(parts)-2))
    return result


def planning(payload, *, locked=False, selected=None):
    groups = payload.get('required_action_clauses') or {}
    if selected and payload.get('shooting_schedule'):
        pids = {pid for key in selected for shot in payload['shooting_schedule'][key].values()
                if not shot.get('reaction_only')
                for pid in shot.get('paragraph_ids', [shot.get('paragraph_id')])}
        groups = {pid: groups[pid] for pid in pids if pid in groups}
    actions = [text for values in groups.values() if isinstance(values, (tuple, list))
               for text in values if isinstance(text, str)]
    notes = [note for pattern, note in CUES if any(pattern.search(t) for t in actions)]
    if payload.get('required_dialogue'):
        notes.append('仅对现场可听对白安排听者反应，画外声不抢口型。')
    if any(t.get('voice_mode') == 'internal' for t in payload.get('required_dialogue', ())):
        notes.append('内心声归原人物，旁人听不见，不安排听者反应。分配到纯内心声且可选机位的镜头，若原稿无必须露嘴的动作，优先用说话人背面、原稿中已有的手部或物件细节，明确拍到的轮廓而非描述整张脸。确需眼神才取眉眼特写（画面下缘止于鼻梁，嘴角及下巴全在框外），不取全脸。已有表情变化由之前分配该动作的镜头完成，不重演。仅当原稿动作或锁定构图要求露嘴时沿用原构图，双唇自然合拢，必需的非说话嘴部动作仍照演。')
    if any(GAP.search(t) for t in actions):
        notes.append('接近但未触碰：机位尽量侧看，两者轮廓间留可辨背景；用明确地标说明停点，遮挡不代替间距。直到原稿接触时才闭合空隙。')
    intro = BRIEF
    if locked:
        intro = intro.replace('未锁时把过密动作按自然落点拆开，已锁时', '切点、段界均已锁定，')
    return '\n'.join([intro, *notes])


EXECUTION = (
    ' Follow the scene arc: an unspoken motive must be visible in restrained body language without naming it. '
    'Differentiate onset, short impulse, momentum, and recovery. Keep the actual state of strain after an impact. '
    ' Carry the same scene light across cuts: repeat a short concrete key-light direction, skin exposure and background hue where applicable. '
    'Keep the same neutral head angle, eyeline and object grip until a scripted change. One restrained change, then settle. '
    'For internal speech respect an eyes-only or object crop throughout. Never reveal a talking face by widening it.'
    ' Use each shot’s camera, light and duration as limits. Treat staging_checks as silent checks, '
    'never as events or output labels. Render the planned change through one or two visible cues, '
    'not a list of emotions. Preserve the locked framing, contact order, momentum, safe occlusion, '
    'reaction timing and endpoint. Keep off-frame state implicit. Prefer one positive physical cue '
    'for the main risk. No invented actions, lens numbers, new sounds or added beats.'
)


GAP = re.compile(r'未(?:碰|触)|尚未(?:碰|接触)|还没(?:碰|触)|半寸|想要揽|欲揽|隔空|悬在|悬停|空隙|尚有距离|\b(?:stops? short|without touching)\b',re.I)


def checks(shot, internal=False):
    """Advisory only. Never reject source, rewrite a quote or drop a shot."""
    text = str(shot.get('director_plan') or '')
    result = []
    # Ignore the previous view when a planned hard cut names it as a starting cue.
    view = re.split(r'硬切(?:到|至)?|切到|切至|转切', text)[-1]
    if re.search(r'(?:眼部|双眼|眉眼|瞳孔)(?:大)?特写|只(?:拍|见|取)眉眼|eyes[ -]only|isolates? the eyes', view, re.I):
        result.append('Eyes only: convey the change with gaze or lids, not visible lips or hands.')
    elif re.search(r'手部特写|手指特写|手部大特写|hands?[ -]only', view, re.I):
        result.append('Hands only: show finger pressure and release, not a facial performance.')
    elif shot.get('shot_scale') in ('wide', 'extreme_wide') or re.search(r'全景|远景|wide shot', view, re.I):
        result.append('Read posture and spacing at this scale, not tiny facial cues.')
    if GAP.search(text):
        result.append('Until the planned contact, keep visible negative space between the approaching contours where framed.')
    if internal and re.search('背影|后脑|背面|手部|袖口|局部', view):
        result.append('Internal audio only. Name visible details, not facial movement. Keep the voice owner facing away or fully outside the insert.')
    elif internal and any(x.startswith('Eyes only') for x in result):
        result.append('Keep only brows and eyes from first to last frame. Bottom edge at the nasal bridge.')
    elif internal:
        result.append('During the inner voice preserve the planned framing. Do not introduce a speaking mouth. No listener responds.')
    flags = [bool(pattern.search(text)) for pattern, _ in CUES]
    if flags[0] or re.search('握|托|松开|接住|换手', text):
        result.append('Track each hand, load and final owner through occlusion.')
    if flags[1] or flags[3]:
        result.append('Show force, timed response and settling in the assigned phase; preserve any cheated contact.')
    if flags[2] or re.search('跟移|跟拍|跟随|横移', text):
        result.append('Prove travel against a landmark; parallax only if the camera translates.')
    if flags[4]:
        result.append('Show supported resistance or drift without adding weather.')
    if flags[7] and not internal:
        result.append('Time the change in gaze or posture to its trigger.')
    start, end = shot.get('start'), shot.get('end')
    if all(type(v) in (int, float) for v in (start, end)) and end > start:
        links = len(re.findall('然后|随即|接着|随后|再|先|最后|才|之后|并将|接下来', text))
        if links >= 2 and links + 1 > end-start:
            result.insert(0, 'Tight timing: coordinate simultaneous work; preserve all ordered beats and words.')
    return result


def attach(item, shots, indexes, shared=()):
    notes = {}
    thoughts = {shared[i]['turn_ref'] for i in item.get('dialogue_refs', ())
                if type(i) is int and 0 <= i < len(shared) and isinstance(shared[i], dict)
                and shared[i].get('voice_mode') == 'internal' and shared[i].get('turn_ref')}
    for number in indexes:
        shot = shots[int(number)-1]
        internal = any(line.get('turn_ref') in thoughts for line in shot.get('dialogue', ()))
        from .scene_performance import cue, LIGHT_BREAK
        hints = checks(shot, internal)
        phase = '' if internal else cue(shot.get('director_plan') or '')
        if internal:
            hints.append('Only the owner experiences the thought. Keep others in their prior state unless a separate scripted event changes it. No answering smile, nod or glance in response to silent words.')
        if phase:
            hints.append(phase)
        if (number == '1' and item.get('previous_end_state_same_scene') is True and
                (item.get('previous_end_state') or {}).get('lighting') and
                not LIGHT_BREAK.search(shot.get('director_plan') or '')):
            hints.insert(0,'Re-establish previous_end_state.lighting in this first frame using the same source and skin tone. When reframing, translate direction relative to the set.')
        if hints:
            notes[number] = ' '.join(hints)
    if notes:
        item['staging_checks'] = notes

