from .video_constraints import MOUTH_PLANNING
from .director_coaching import ACTION_PLANNING
"""Shared directing instructions, without inventing or judging source events."""

_SPEECH_PACE = (
    'Use an everyday conversational voice at moderate volume when no special emotion is established. '
    'Let source-supported emotion and context shape pace, volume and pauses: anger may be fast and forceful; grief may slow, pause or catch in the throat. '
    'Avoid an unsupported forced low register, breathy delivery, heavy emphasis or drawn-out tails; retain required shouting, crying, hesitation and physical effort. '
    'Keep every word clear and complete; never rush, slur, omit or repeat words just to fit the clip. '
    'A camera cut or a new clip does not itself change the speaker, voice timbre, emotion or addressee. '
    'Perform the assigned part as a continuation when it begins inside the same source turn, not as a fresh announcement. '
)
PREVIOUS_CADENCE = (
    'Begin speaking promptly when the planned action permits. Connect sentences and replies at a natural pace with short, quiet turn-taking pauses. '
    'Continue the voice through a planned cut when speech carries across it. Use longer silence only for scripted pauses, necessary intervening action, or locked speech timing. '
    'Place spare hold time after the completed exchange.'
)

SPEECH_CADENCE = (
    'Begin speaking promptly when the planned action permits. Connect sentences and replies at a natural pace with short, quiet turn-taking pauses. '
    'Read each thought in one flowing delivery through cuts, reaction shots and consecutive tags of the same line. '
    'Pause only for meaning or a scripted hesitation, interruption or action. Never stall mid-phrase to fill time. '
    'Use spare time for the action result or reaction after the exchange.'
)

ACTION_BEAT = (
    'For each key physical action, describe the visible starting state, the performer and target, '
    'the movement or contact in the order it happens, and the resulting position or object state. '
    'Give a new performer a clear clause. Keep genuinely simultaneous actions simultaneous. '
    'Carry the resulting state into the next shot so completed actions happen once.'
)
SPEECH_PACE = _SPEECH_PACE + 'Execute the locked speech windows and words exactly; do not change segment duration or add speech beyond this clip.'
ORDERED_SPEECH_PACE = _SPEECH_PACE + (
    'Choose speech onset and end naturally inside each assigned shot, keeping its fixed cut points and the ten-second segment. '
    'Perform the listed dialogue once in order. Continue the same speaker and voice over a listener reaction or an empty cutaway.'
)

# Planning allocates the utterance; expansion executes the already locked part.
NATURAL_TURN_PLANNING = (
    'Favor a slightly tighter dramatic rhythm: begin the source-supported action or dialogue promptly when the scene permits, and remove gratuitous lead-in waits. '
    'Combine simultaneous action and speech only when the source and natural performance allow it; choose purposeful cuts or reactions that preserve the locked dialogue. '
    'Keep consecutive sentences and replies together at a natural pace with short, quiet turn-taking pauses. Preserve an explicit silence or the time needed for an intervening source action. '
    'When the source allows, let a brief listener reaction happen during the original speaker’s line. Move cut points or keep a question and its immediate reply in the same segment before inserting any silent hold. '
    'Use spare time after the exchange. If a conversation must continue across segments, place the break at a natural speech boundary with a short closing margin and resume promptly when the required action permits. '
    'Preserve meaningful emotional pauses, original timing evidence and complete actions and dialogue. Do not accelerate speech, replay content or invent activity to fill time. '
    'Keep a complete spoken sentence in one segment when it fits naturally. When a turn must span segments, prefer the end of a complete sentence, '
    'then a natural pause after a complete clause, sense group or list item. Use punctuation as a cue and check that the break sounds natural aloud. '
    'Keep names, contractions, articles with nouns, prepositions with objects and phrasal verbs together. '
    'Keep tightly linked English phrases intact, such as “want to take me out” and “didn’t mean to leave”. '
    'For Chinese, keep names and their titles, compound words, numbers with their units, and short dependent phrases intact. '
    'Keep a negation with its predicate, a short 把 or 被 construction with its action, and an action with its result complement, '
    'as in “没听清楚”, “把话说清楚” and “三年”. Keep dependent particles such as 的、了、呢、吧、吗 with the phrase they belong to. '
    'A complete Chinese sense-group boundary can be “我当时没多想，｜后来才发现不对。” The bar only shows where to split; retain the exact source punctuation and words. '
    'The supplied safe_split_offsets only protect lexical boundaries; '
    'they do not prove that a phrase is natural or that the time is sufficient. '
    'Allocate speech time from the complete utterance, source-supported emotion, pauses and simultaneous actions before '
    'choosing segment boundaries. If a complete phrase does not fit, redistribute its window or, only when the current '
    'response shape and repair scope permit multiple segments, add a ten-second segment; '
    'do not cram words into remaining time. Across parts of one turn_ref, preserve its original speaker identity, '
    'supported addressee, vocal age/gender and emotional trajectory unless the frozen source explicitly establishes a voice change. '
    'A listener, costume reference, child/chibi image, reaction shot or new segment is never evidence for changing voice ownership. '
    'Within a segment, a long turn may continue over the listener’s silent reaction, an empty cutaway, or a medium-to-close view. '
    'Keep its speaker, voice and consecutive words continuous across cuts; a picture cut adds no vocal pause. '
    + MOUTH_PLANNING +
    'For cutaways, use off_screen for permitted ordinary speech when its speaker is outside the frame. '
    'Complete the last word naturally without a fixed silent tail. '
    'If the phrase does not fit at a natural pace, move the split or allocate more time. Resume at the exact next word with the same speaker, '
    'the same bound voice reference when available, and the same emotional trajectory. '
    'Resume an unfinished turn in the next eligible shot, or at the beginning of the immediately following segment. '
    'Do not insert an entire silent ten-second segment inside an unfinished turn. For an explicit intervening source event, place the natural break around it, '
    'or keep the voice over the reaction with non-speakers closed-mouth where the source allows. '
    'If a speech part moves during repair, update the affected shot descriptions and director plans along with its source range. '
    'A shot that loses its audible line keeps its planned visual actions, without a direction to begin, continue or finish speaking. '
    'During repair, the current protocol scope and locked fields take precedence: do not change a locked delivery '
    'or add segments to a single-segment response, and preserve unaffected content outside that scope. '
    'Do not require a cut for every line or invent an action to create one. '
    'Privately compare every adjacent segment boundary: the source ranges join without a missing or repeated character, '
    'the phrase break is natural, and speaker, recipient, voice and source-supported emotion still agree. '
    'Use the existing fields only; do not output this comparison or another copy of the dialogue. '
)

CAMERA_MOVE_DETAILS = (
    'the starting framing and its subject or scene anchor, the movement type, direction and path, '
    'and the ending framing or focus target'
)

STORYBOARD_FRAMING_RULES = (
    'STORYBOARD_FRAMING: Choose the shot size and viewpoint for what the audience needs to see at that beat. '
    'Use a medium shot or two-shot for positions, eyelines and the path of an action; move closer to read a performance. Keep a useful two-shot through sustained shared action. '
    'Use a close detail for a meaningful expression, contact, object or result. After that detail registers, show its source-supported outcome '
    'or the affected person’s reaction. Return to a closer performance or a medium relationship view when that clarifies the consequence, '
    'or keep it visible in the current frame. At each same-scene boundary, compare the previous closing scale with this opening. '
    'From a medium or wider two-shot, cut in to the face, hand or point of contact driving the next beat. From a close-up, cut out to a two-shot or wider view revealing the reaction, route or change of distance. '
    'A question, challenge or new discovery can motivate a shot/reverse-shot between speaker and listener. Vary the scale or viewpoint with the beat; avoid a run of interchangeable medium close-ups. '
    'Stay with a sustained gesture or long line when an extra cut would obscure it. '
    'Reserve wide and extreme-wide views for large-scale action or a grand setting; use purposeful movement, landmarks, relative sizes and changing silhouettes to show scale. '
    'For an over-the-shoulder view use the issued references to name whose shoulder is foreground and what is in focus; '
    'keep eyelines and the established side of the axis through reverse shots. '
    'For every moving shot, use director_plan to specify ' + CAMERA_MOVE_DETAILS + '. Add speed and amplitude when they affect what the viewer sees. '
    'A push or pull moves the camera in depth; a zoom changes focal length from a fixed position. A truck moves laterally; a pan pivots from a fixed position. '
    'Use tracking to follow a moving subject to a named place, or a lateral move past a real foreground edge to reveal what lies behind it. Limit foreground obstruction to what the composition needs. '
    'A pullback can let a detail register before revealing the people or space around it. Where the subjects already share the composition, '
    'a single focus shift can pass the viewer’s attention between them. Keep a fixed camera when it best shows the action landing, a detail or a reaction. '
    'Use a high or low angle, arc or aerial view when the new viewpoint clarifies the scene. Restrained handheld motion may use natural micro-movement, '
    'force-driven vibration or a small framing correction. '
    'Give each cut a reason: new story information, progress in an action, a visible result or a source-supported reaction. '
    'When only distance or a slight angle changes on the same beat, prefer a continuous move if useful. Count only actual cuts as boundaries between planned shots. '
    'Avoid decorative cuts, empty holds or replaying a completed action. '
    + ACTION_PLANNING + ' ' + ACTION_BEAT + ' Carry direction, hand positions, prop placement and the exact phase of the action through the cut. '
    'Carry established positions, posture, eyelines and held objects into the opening of a continuing scene. '
    'Use a listener reaction when the line motivates it; the listener stays silent and the original voice continues if the line is still in progress. '
    'Stage a group reaction in the existing composition or give it one of the planned shots. Never add another cut inside a shot description. '
    'Apply these choices only to shots the current request may plan or change. Preserve locked framing and camera movement in a timing-only repair.'
)

SPATIAL_PLANNING = (
    '\nSPATIAL_CONTINUITY_PLAN_V1: In each continuous scene, establish one interaction or movement axis '
    'from the source action and the scene layout. In each director_plan state the relevant people’s '
    'screen-left/screen-right placement, eyeline targets and camera side concretely using this shot’s '
    'issued actor notation. Keep shot/reverse-shot cameras on the same side of the 180-degree axis; '
    'do not swap screen direction or mirror the room merely for variety. A close-up, listener reaction '
    'or empty insert does not reset geography, day/night or the axis. For movement, retain established '
    'travel direction and the actor/action/recipient relationship. Repeat only the spatial and lighting '
    'facts needed to make each independently generated segment unambiguous. Carry actual resulting '
    'positions relative to fixed scene landmarks and gaze targets into end_state.position/gaze; '
    'an end state never substitutes for performing the source action in a shot. When a source-supported '
    'movement changes the axis, show that continuous movement or a neutral/re-establishing view before '
    'using the new side. Do not invent movement, a time jump or an axis change to justify a cut. '
    'A new source scene, flashback or explicit time change may establish its own continuity; a return '
    'to the same location is not automatically the same time. If the source does not specify a camera '
    'side, choose a consistent filming layout without presenting that choice as a source fact. '
    'At the first shot of a continuing segment explicitly carry forward the previous established location, day/night, '
    'person-to-landmark positions, eyelines and camera side; saying only same scene or same axis is insufficient. '
    'Use the actual current shot cast and the issued notation for off-camera targets; do not bring a listener on screen '
    'just to describe a gaze target. '
    'Distinguish physical left/right relative to an identified person or landmark from screen-left/screen-right. '
    'For a scripted change of place show start, route and arrival within the planned coverage; establish the new axis from the new positions, or the shared gaze for side-by-side viewing. '
    'Preserve vehicle seats and fixed fittings; for a mirror distinguish the real person, reflected image, angle and focus. '
    'Carry the prior position, action phase, locked LOOK, prop location and environmental state into the continuing segment. '
    'A LOOK identifies the person and base outfit. For a scripted layer change show the removal or putting-on once; track who wears, holds or sets down that item in the existing end_state. '
    'Within that source scene restate the resulting state briefly in each relevant director_plan (for example, the coat remains off), including after a cutaway or a segment boundary, until the source changes it. '
    'At a new source scene use its locked LOOK and its own script; resume the pictured layers by default without staging an invented dressing action. Handling a separate garment never changes what is worn. '
    'For each injury actually established in the source, read the whole scene before staging it. From its onset, use one short, consistent description for that injury on that person. '
    'Use the scripted anatomical site and side wherever specified. For unspecified details the storyboard planner decides from context: choose a plausible site or side once when needed for staging, or keep it general. '
    'Reuse that choice and the same wording in each relevant director_plan, even after a reaction shot or a segment boundary. Anatomical left/right belongs to the person, regardless of camera angle. Keep separate injuries distinct. Describe only what is visible or affects the action. '
    'A cut, new video segment or temporary absence within that scene preserves the condition. If treatment, worsening or recovery occurs, show the original event once and use the resulting condition from that point; a bandage alone does not imply recovery. '
    'At a new source scene, including a return to the same location, carry an old injury only if the new scene mentions or depicts it as current. Otherwise omit the old injury from directions without inventing a healing event. '
    'Treat temporary physical condition as performance, separate from permanent LOOK design. Show it in the relevant shot, not solely in end_state. Preserve original dialogue verbatim without adding a spoken description. '
    'An explicitly issued replacement prop keeps the established quantity, location and action state unless the source changes them. '
    'Show taking out, using and putting away a prop only as scripted. At a handoff establish a free hand, a secure grip and the releasing hand in order. Convey weight with displacement, support, contact and synchronous physical sound. For parallel action use a shared time interval and distinguish each location and performer. '
    'A location reference supplies layout, scale, materials and atmosphere. Compose each shot in real depth with occlusion and parallax from its planned camera; relight for script time. Never display the reference as a still or a 2D crop, zoom, mirror, pan, projection, pasted plane or warp. '
    'Only an explicitly designated and supplied starting frame or prior ending frame serves as a frame anchor; when only a preceding end state is supplied, match that state. '
    'Default to a straight hard cut at an actual edit. After planning the full episode, compare the last shot and first shot at every adjacent segment boundary. During repair, apply the same comparison to the boundaries touched by the replacement. For new automatic plans use opening_frame_mode independent. Match the last action state in the new composition without copying a still or re-enacting the ending. Respect existing locked frame choices in repairs. For a same-scene hard cut, explicitly anchor the new angle to the established location landmarks, positions, eyelines, props and current action phase. With an older schema, describe the actual opening in director_plan. '
    'For a match on action, time, shape or natural occlusion name the source-supported matching feature, outgoing and incoming points; preserve motion direction, speed and phase, shared instant or matching contour. Show the action once across the cut, including contact and reaction to the same impact. '
    'Use direct cuts only, including when a script uses a stylistic transition marker. Keep real lighting changes, power failures and dark scenes as scripted physical events. '
    'Use continuous motion within each planned shot; preserve continuous action and screen direction across cuts. Apply explicitly scripted slow motion, skipped frames or afterimages only to the specified action and interval. '
    'At a continuing scene boundary, record the finishing position, orientation and hand, injury or held-object state that the next beat relies on. In the first shot of the continuation, stage the next action relative to the same physical landmarks and respect the interior or exterior in the source heading. '
    'On a continuing beat keep each visible actor’s own emotional intensity in end_state.pose through observable face and body tension. Mention the working hand, item count, grip and changed state when relevant. Resume those states in the next director_plan. A reverse view does not transfer a smile to the listener. Change expression only on a scripted trigger, showing the transition. Stagger depth in groups, keeping the acting face, eyeline and contact visible. Keep reach and travel physically possible; no overlapping faces, duplicate objects or resets of a spill or wiped surface. Use the existing director_plan and end_state fields; do not return a second planning table.\n'
)

SPATIAL_EXECUTION = (
    'Within each continuous scene, maintain the locked screen positions, eyelines and travel direction. Keep the camera on the '
    'established side of the 180-degree interaction axis through shot/reverse-shot and reaction cuts; '
    'do not mirror the layout or swap people. Change sides only through the continuous movement or '
    're-establishing view explicitly present in the locked plan. A close-up or empty cutaway does '
    'not reset the axis, location or lighting. An explicit new source scene or time transition may establish '
    'its own layout and lighting as specified in the locked plan.'
)
