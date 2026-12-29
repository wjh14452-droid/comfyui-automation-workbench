"""Explicit model-planned Q identities; no inference from names or screenplay text."""
import json


def is_chibi(asset):
    if not isinstance(asset,dict):return False
    definition=asset.get('definition') or {}
    if isinstance(definition,str):
        try:definition=json.loads(definition)
        except ValueError:return False
    return isinstance(definition,dict) and definition.get('representation')=='chibi'


PLAN_RULE = (
    '原稿明确出现Q版、chibi或人物的卡通小人形态时，建立独立CHARACTER身份和专属LOOK，不能仅在真人身份备注“Q版沿用本人”。'
    'Q版CHARACTER的definition.representation="chibi"，name和source_name明确带Q版，source_character_ref可指向对应真人身份但只用于来源关联，不是身份别名、对白或音频继承；'
    'Q版的source_name及aliases只列原文对应Q版称谓，不把不带Q版的真人姓名注册成Q版通用别名。人物重要级别按原角色沿用，不凭Q版另造男女主。'
    'Q版一套专属固定基础造型，LOOK归属Q版CHARACTER；剧情临时表情、动作与表现特效写入相应分镜，不各建一个Q版人物或服装。Q版不占真人服装槽，不套用真人前中后三套规则。'
    '在规划阶段锁定Q版头身比例、脸部、服装和表现风格并保留原文证据；Q版不是童年或婴儿，不因外形变小修改年龄。'
    'Q版身份按自己的CHARACTER编号独立绑定一份声音参考，不自动继承真人音频；保留Q版段落原有对白及动作，真人对白不复制给Q版，Q版对白不改绑真人。'
    '仅按原稿明确的Q版出场范围使用此形态，回到真人后引用原真人身份。项目画风对Q版主体采用明确的Q版表现例外，其他人物和环境保持原有画风。'
)
RELATION_RULE = (
    '原稿的Q版段落绑定definition.representation="chibi"的独立CHARACTER及其LOOK，真人段落绑定真人身份；'
    'source_character_ref仅表示原型来源，不允许因此把Q版和真人身份或对白合并。'
    'Q版转换按原稿边界关联，不虚构变身或把相邻正常段落改成Q版；同段有真人与Q版时分别列出正确身份和造型。'
    '若同一物理场景的不同行明确开始或结束Q版表现，在不重复原文段落的前提下按该边界拆分连续关系范围，'
    '每一范围沿用同一个地点ID和原有日夜，仅登记该范围实际适用的真人或Q版身份；不能把后续Q版带入前一段的普通对白。'
    '人物何时恢复真人或是否持续为Q版以原稿证据为准；不能因为切场、换集或同名自行推断。'
    '缺少Q版身份或LOOK时明确报相应缺项，不用真人LOOK冒充。'
)
STORYBOARD_RULE = (
    'Q版与真人是不同的目录身份、视觉造型和声音绑定。遵循原稿及场次关系的Q版出场范围；'
    'Q版台词只绑定Q版speaker_ref及Q版LOOK，真人台词只绑定真人speaker_ref及真人LOOK，保留原句，不复制或删减对白。'
    '原稿明确仅Q版做的动作不能转给真人。Q版不是童年，不凭小头身或卡通外观推定儿童声音；'
    '音频只使用绑定给该Q版CHARACTER编号的一份录音；未绑定时按该Q版身份已确定的声音性别和年龄生成，不借用真人音频。'
)
IMAGE_STYLE = ('Source-specified chibi character: stylized cartoon rendering with the locked chibi head-to-body proportions, '
               'face and outfit. This identity is not a photorealistic human or an age-reduced child.')
VIDEO_STYLE = ('Source-defined characters explicitly marked representation=chibi retain their locked cartoon appearance '
               'and chibi proportions, overriding photorealism only for those identities. '
               'Do not turn the normal human cast or surrounding environment into chibi. '
               'Keep each chibi identity, its scripted speech and its separately bound voice distinct from its human counterpart.')
