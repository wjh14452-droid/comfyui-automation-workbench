"""An exact, derived continuation ledger; no rewritten speech or plot review."""
import re
from dataclasses import dataclass


_SPOKEN_CONTINUATION = re.compile(
    r'(?:接续|接着|继续|说完|说出剩余|完成).{0,14}(?:陈述|说话|台词|对白|句子|话语|发言|未说完|结论)'
    r'|(?:接着说|接续对白|继续陈述|继续发言|说完这句)'
    r'|\b(?:continues?|resumes?|finishes?|completes?)\s+(?:speaking|talking|'
    r'(?:his|her|their|the)\s+(?:statement|sentence|line|speech|reply))\b',
    re.I,
)


@dataclass(frozen=True)
class _Part:
    segment: int
    shot: int
    line: int
    value: dict


@dataclass(frozen=True)
class Bridge:
    origin: _Part
    target_segment: int
    target_shot: int


def _parts(segments):
    return [
        _Part(si, hi, di, part)
        for si, segment in enumerate(segments)
        for hi, shot in enumerate(segment.get('shots', ()))
        for di, part in enumerate(shot.get('dialogue', ()))
        if isinstance(part, dict)
    ]


def _adjacent_words(left, right):
    end = left.get('part_end')
    return (left.get('turn_ref') and left['turn_ref'] == right.get('turn_ref')
            and type(end) is int and end == right.get('part_start')
            and all(left.get(key) == right.get(key) for key in ('speaker_choice', 'speaker_ref')))


def bridge_moves(segments, turns, bindings):
    """Reuse a source-backed delivery shot when a legacy plan left a silent clip inside a turn."""
    from .scene_reference_integrity import shot_time
    from .storyboard_repair import speech_seconds

    parts = _parts(segments)
    occupied = {part.segment for part in parts}
    moves = []
    previous_target = None
    for index, (left, right) in enumerate(zip(parts, parts[1:])):
        preceding_segment = previous_target if previous_target is not None else left.segment
        previous_target = None
        destination = preceding_segment + 1
        if destination >= right.segment or destination in occupied or not _adjacent_words(left.value, right.value):
            continue
        turn = turns.get(right.value['turn_ref']) or {}
        speaker = right.value.get('speaker_choice') or right.value.get('speaker_ref') or turn.get('speaker_ref')
        source_id = turn.get('source_paragraph_id')
        text = turn.get('text')
        start, end = right.value.get('part_start'), right.value.get('part_end')
        if (not speaker or not source_id or not isinstance(text, str)
                or turn.get('voice_mode') not in ('spoken', None)
                or turn.get('ambiguous_visual') or turn.get('ambiguous_visual_mixed')
                or type(end) is not int or not 0 < start < end <= len(text)
                or start not in (turn.get('pause_candidate_offsets') or ())
                or any(part.value.get('delivery', 'source') != 'source'
                       or {'start', 'end'} & part.value.keys() for part in (left, right))):
            continue
        if any(left.value.get(key) != right.value.get(key) for key in
               ('addressee_ref', 'voice_evidence_ref', 'voice_stage', 'voice_gender')):
            continue
        # A longer gap can be closed safely in one move when the moved part
        # finishes its turn. Otherwise leave the range together for planning.
        if (destination + 1 < right.segment and index + 2 < len(parts)
                and _adjacent_words(right.value, parts[index + 2].value)):
            continue
        donor = segments[right.segment]['shots'][right.shot]
        place = donor.get('scene_ref')
        time = shot_time(donor.get('director_plan'))
        if not place or not time:
            continue
        if any(shot.get('scene_ref') != place or shot_time(shot.get('director_plan')) != time
               for segment in segments[preceding_segment:right.segment+1] for shot in segment.get('shots', ())):
            continue
        donor_actor = _visible_binding(donor, bindings, speaker)
        if not donor_actor:
            continue
        seconds = speech_seconds(text[start:end],turn) + .5
        for shot_index, shot in enumerate(segments[destination].get('shots', ())):
            lo, hi = shot.get('start'), shot.get('end')
            if (source_id not in shot.get('source_paragraph_ids', ())
                    or _visible_binding(shot, bindings, speaker) != donor_actor
                    or not _SPOKEN_CONTINUATION.search(' '.join(str(shot.get(key) or '')
                                                               for key in ('director_plan', 'description')))
                    or type(lo) not in (int, float) or type(hi) not in (int, float) or seconds > hi-lo):
                continue
            moves.append(Bridge(right, destination, shot_index))
            occupied.add(destination)
            previous_target = destination
            break
    return moves


def resume_at_opening(segments, turns, bindings):
    """Close a long hole inside a turn before expansion, never on a frozen prompt."""
    from .scene_reference_integrity import shot_time
    from .storyboard_repair import speech_seconds
    parts = _parts(segments)
    repaired = []
    for left, right in zip(parts, parts[1:]):
        if right.segment != left.segment + 1 or not right.shot or right.line or not _adjacent_words(left.value, right.value):
            continue
        turn = turns.get(right.value['turn_ref']) or {}
        if (turn.get('voice_mode') != 'spoken' or any(turn.get(k) for k in
                ('ambiguous_os','ambiguous_visual','speaker_choices','ambiguous_visual_mixed'))
                or any({'start','end','speaker_choice'} & row.keys() or row.get('delivery') not in ('off_screen','source')
                       for row in (left.value,right.value))
                or any(left.value.get(k) != right.value.get(k) for k in ('addressee_ref','voice_stage','voice_gender'))):
            continue
        prev = segments[left.segment]['shots']
        shots = segments[right.segment]['shots']
        target, donor = shots[0], shots[right.shot]
        if (left.value not in prev[left.shot]['dialogue'] or right.value not in donor['dialogue']
                or len(donor['dialogue']) != 1 or target.get('dialogue')
                or not isinstance(donor.get('start'),(float,int)) or donor['start'] < 4):
            continue
        source = turn.get('source_paragraph_id')
        actor = turn.get('speaker_ref')
        text = turn.get('text','')
        start,end = right.value.get('part_start'),right.value.get('part_end')
        span = prev[left.shot:] + shots[:right.shot+1]
        lighting = shot_time(target.get('director_plan'))
        if (not actor or not source or not lighting or not target.get('scene_ref')
                or type(end) is not int or type(start) is not int or not 0 < start < end <= len(text)
                or not _visible_binding(target, bindings, actor)
                or not isinstance(target.get('end'),(int,float))
                or speech_seconds(text[start:end],turn)+.3 > target['end']
                or not re.search(r'接着说|继续(?:追问|质问|说|回答|发言)|说完|追问|续句|接上句|continu(?:e|es|ing) (?:to speak|speaking|his|her|the)',target.get('director_plan',''),re.I)
                or any(h.get('scene_ref')!=target['scene_ref'] or shot_time(h.get('director_plan'))!=lighting
                       or source not in h.get('source_paragraph_ids',())
                       or re.search(r'停顿|打断|停了|沉默片刻|停下话头|隔了|after a pause|interrupt',h.get('director_plan',''),re.I)
                       for h in span)):
            continue
        line = donor['dialogue'].pop(0)
        line['delivery'] = 'source'
        target.setdefault('dialogue',[]).append(line)
        repaired.append({'segment_index':right.segment,'from_shot':right.shot+1,'to_shot':1,'turn_ref':line['turn_ref']})
    return repaired


def _visible_binding(shot, bindings, speaker):
    matches = [entry.get('binding_ref') for entry in shot.get('visible_characters', ())
               if bindings.get(entry.get('binding_ref'), {}).get('person_ref') == speaker]
    return matches[0] if len(matches) == 1 else None


def apply_bridges(segments, moves):
    # Reverse order keeps original line indices stable when one donor moves twice.
    for move in reversed(moves):
        donor = segments[move.origin.segment]['shots'][move.origin.shot]['dialogue']
        target = segments[move.target_segment]['shots'][move.target_shot]
        target.setdefault('dialogue', []).append(donor.pop(move.origin.line))


def clip_links(segments, segment_ids):
    """Record actual neighboring speech allocations, including old plans with a gap."""
    parts = _parts(segments)
    result = {}
    for left, right in zip(parts, parts[1:]):
        if (left.segment == right.segment or not _adjacent_words(left.value, right.value)
                or any(p.value.get('delivery') == 'visual_only' for p in (left, right))):
            continue
        left_id, right_id = segment_ids[left.segment], segment_ids[right.segment]
        result.setdefault(left_id, {})['out'] = {'segment':right_id, 'shot':right.shot+1,
                                                'gap':right.segment-left.segment-1}
        result.setdefault(right_id, {})['in'] = {'segment':left_id, 'shot':left.shot+1,
                                                'gap':right.segment-left.segment-1}
    return result


def ledger(candidate, turns):
    """Track all ranges, not just a high-water mark that can hide middle gaps."""
    rows = []
    by_ref = {}
    for order, turn in enumerate(turns):
        ref = turn.get('turn_ref'); length = turn.get('char_length')
        if not ref or ref in by_ref or type(length) is not int or length <= 0:
            continue
        row = {'turn_ref':ref, 'speaker_ref':turn.get('speaker_ref'), 'order':order,
               'required_range':[0, length], 'parts':[], 'missing_ranges':[], 'duplicate_ranges':[]}
        by_ref[ref] = row; rows.append(row)
    cursor = (0, 0)
    for si, item in enumerate(candidate.get('segments', [])):
        if not isinstance(item, dict) or not isinstance(item.get('segment', item), dict):
            continue
        for hi, shot in enumerate(item.get('segment', item).get('shots', [])):
            if not isinstance(shot, dict):
                continue
            for line in shot.get('dialogue', []):
                if not isinstance(line, dict):
                    continue
                row = by_ref.get(line.get('turn_ref'))
                if row is None:
                    continue
                a, b = line.get('part_start'), line.get('part_end')
                length = row['required_range'][1]
                if type(a) is not int or type(b) is not int or not 0 <= a < b <= length:
                    continue
                position = (row['order'], a)
                row['parts'].append({'segment_index':si, 'shot_index':hi, 'range':[a,b],
                                     'out_of_order':position != cursor})
                cursor = (row['order']+1, 0) if b == length else (row['order'], b)
    for row_index, row in enumerate(rows):
        length = row['required_range'][1]
        events = {0:0, length:0}
        for part in row['parts']:
            a, b = part['range']; events[a] = events.get(a, 0)+1; events[b] = events.get(b, 0)-1
        count = 0; previous = 0
        for point in sorted(events):
            if previous < point:
                key = 'missing_ranges' if count == 0 else 'duplicate_ranges' if count > 1 else None
                if key:
                    row[key].append([previous, point])
            count += events[point]; previous = point
        row['complete'] = not row['missing_ranges'] and not row['duplicate_ranges'] and not any(p['out_of_order'] for p in row['parts'])
        row['resume_before_turn_ref'] = rows[row_index+1]['turn_ref'] if row_index+1 < len(rows) else None
    return rows


def prepare(payload):
    # Source words occur only in required_dialogue; this is an index, not another
    # copy of the script. Absolute offsets refer to Unicode codepoints.
    turns = payload.get('required_dialogue', [])
    payload['dialogue_continuation_order'] = [
        {'turn_ref':t['turn_ref'], 'required_range':[0, t['char_length']],
         'next_turn_ref':turns[i+1]['turn_ref'] if i+1 < len(turns) else None}
        for i, t in enumerate(turns)]
