"""Acting and edit choices made only on freshly planned scenes."""
import re
from .video_tail_continuity import compatible_cut, continuous_scene

DIRECTOR = (
    '先按场次读完人物目标、误判、转折、后果，再把压力变化分给原有动作，不输出分析。'
    '台词和真实意图相反时，用一句克制的眼神与口角反差说明；只在刺激到达时变化一次，表情跨镜延续。'
    '仅现场可听的对白，反打拍有依据的听者反应；内心声期间旁人只延续原状态，不因心声改变视线、微笑或点头；长句按意群切换景别，声线不重置。'
    '突发动作前慢、发力短促、受力立即位移，撞到阻挡物才减速，余势自然收束。'
    '只有同场同机位、人物构图不变且动作稳定，才在首镜开头单独写“原机位接续”。高速位移中切镜改用独立起镜，写清运动方向与相位，说明手位、光向、视线和运动阶段；换机位写明角度与可见范围。'
)
# Only fixed notes reach the instruction field. Source verbs are evidence, never commands.
TURN = re.compile(r'假意|佯|心思一转|冷笑|冷冷一笑|似笑非笑|讥|试探|压下|克制|嘴角|强笑|勉强笑|掩饰|得意|信心大增|\b(?:smirk\w*|feign\w*|pretend\w*)\b', re.I)
FORCE = re.compile(r'踢|踹|推倒|撞上|冲撞|撞在|推开|飞退|倒飞|摔出|击飞|格挡|反折|扣住|重重|\b(?:kick|throw|shove|slam|recoil)\w*\b',re.I)
AFTER = re.compile(r'捂腹|捂着|疼痛|忍痛|痛苦|瘫坐|跌坐|弓腰|蜷缩|跌倒|爬不起来|直不起腰|\b(?:wince|hunch|clutch)\w*\b',re.I)
RUSH = re.compile(r'猛地|突然|骤然|瞬间|迅速|飞快|慌忙|\b(?:suddenly|abruptly)\b',re.I)
SWITCH = re.compile(r'独立起镜|换机位|换轴|反打|跳切|硬切|切到|转场|时间跳|闪回|片刻后|次日|翌日|熄灯|关灯|开灯|变装|换装|镜头切|几秒后|cut to|reverse angle|fade',re.I)


def cue(text):
    if AFTER.search(text) and not FORCE.search(text):
        return 'Carry the existing strain in posture through the reaction. No second impact or instant recovery.'
    if FORCE.search(text):
        return ('For the planned stage only: brief impulse, immediate recoil and travel in the same direction. '
                'Keep the lead-in and recovery distinct. Preserve staged clearance; no repeated blow.')
    if TURN.search(text):
        return ('Keep the private intention distinct from the public expression. Use one small, visible change '
                'on the cue, then hold it. Never assign the other actor this reaction.')
    if RUSH.search(text):
        return 'Accelerate at the cue and let the remaining movement settle naturally.'
    return ''


def arc(payload, selected=None):
    """Provide a sparse ordered map, scoped to each real scene and issued page."""
    actions=payload.get('required_action_clauses') or {}
    scenes=(((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or [])
    by_pid={pid:i for i,s in enumerate(scenes) for pid in s.get('source_paragraph_ids',())}
    groups=payload.get('shooting_schedule') or {}
    notes=[]
    for sid in selected or groups:
        for key,shot in groups.get(sid,{}).items():
            if not re.fullmatch(r'S[0-9]+',str(sid)) or not re.fullmatch(r'shot_[1-4]',str(key)):
                continue
            if shot.get('reaction_only'):
                continue
            pids=shot.get('paragraph_ids') or [shot.get('paragraph_id')]
            parts=[x for p in pids for x in actions.get(p,()) if isinstance(x,str)]
            text=' '.join(parts)
            tags=[]
            if TURN.search(text):tags.append('表里反差')
            if FORCE.search(text):tags.append('瞬时发力与位移')
            elif RUSH.search(text):tags.append('突然加速')
            if AFTER.search(text):tags.append('余势与后续状态')
            if tags:
                ident=(by_pid.get(pids[0]),tuple(tags))
                if not notes or notes[-1][0]!=ident:
                    notes.append((ident,[]))
                notes[-1][1].append(f'{sid}.{key}')
    # Only short fixed labels and locally generated shot keys, never source prose.
    return '；'.join('/'.join(values[:5])+' '+','.join(tags)
                     for (_,tags),values in notes[:8])


MATCH = re.compile(r'(?:^|[，,。；;：:\s])(?:原机位接续|同机位延续|承接原构图)(?=$|[，,。；;：:\s])')
UNSTABLE = re.compile(r'高速|飞退中|飞行中|急速|冲刺|甩镜|坠落中|剧烈摇晃|正在奔跑|运动中切|逆轴|换角度|切至|转场|黑场|淡入|突然亮起|失去照明|时间推移')
LIGHT_BREAK = re.compile(r'转场|闪回|切回现实|开灯|关灯|熄灯|天亮|变暗|变亮|亮起|断电|光线骤变|次日|翌日|日转夜|夜转日|lights? (?:come on|go out)|blackout|flashback|next morning',re.I)


def select_opening(previous, current, *, scenes, supported=True):
    """For an uncommitted opening only. Never change a frozen user selection."""
    if not supported or not previous or not current or not continuous_scene(previous,current,scenes):
        return 'independent'
    last,first=previous['shots'][-1],current['shots'][0]
    # The caller passes only an uncommitted plan. A stored independent
    # decision is authoritative even if prose suggests the same composition.
    if current.get('opening_frame_mode') == 'independent':
        return 'independent'
    start=first.get('director_plan') or ''
    prior=last.get('director_plan') or ''
    if not isinstance(start,str) or not isinstance(prior,str):
        return 'independent'
    if (not MATCH.search(start[:100]) or SWITCH.search(start) or LIGHT_BREAK.search(start)
            or UNSTABLE.search(start) or UNSTABLE.search(prior[-60:])):
        return 'independent'
    if not first.get('visible_characters'):
        return 'independent'
    for shot in (first,last):
        if any(not isinstance(ref,str) for ref in (shot.get('prop_refs') or ())):
            return 'independent'
    if set(first.get('prop_refs') or ())!=set(last.get('prop_refs') or ()):
        return 'independent'
    def phase(s):
        return re.match(r'^(清晨|傍晚|黄昏|凌晨|白天|深夜|夜|日|晨|昼|晚|day|night|dusk|dawn)',s.strip(),re.I)
    a,b=phase(prior),phase(start)
    if not a or not b or a[0].lower()!=b[0].lower():
        return 'independent'
    if compatible_cut(previous,dict(current,opening_frame_mode='previous_tail'),scenes=scenes):
        return 'previous_tail'
    return 'independent'


def project_shot(shot):
    refs=shot['shot_references']
    return {**shot, **refs, 'scene_ref':refs.get('scope_ref')}


def route_fresh(previous, current, scenes):
    tail=(previous.get('following_shots') or [previous['first_shot']])[-1]
    return select_opening({'shots':[project_shot(tail)]},
                          {'shots':[project_shot(current['first_shot'])]},scenes=scenes)

