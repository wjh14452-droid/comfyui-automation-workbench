"""Shared source instructions; preserve narration and spoken mentions verbatim."""
import re

SCENE_NUMBER=re.compile(r'^[^\S\r\n]*[▲△【\[]?[^\S\r\n]*(\d{1,3})[^\S\r\n]*[-—－][^\S\r\n]*(\d{1,3})(?!\d)'
                        r'(?=$|[^\S\r\n]|[.、:：】\]\r\n]|(?:日|夜|晨|昏|清晨|凌晨|傍晚|黄昏|上午|下午|中午|白天|黑夜|内|外)(?=[/／\s]|$)|(?:INT\.|EXT\.|DAY\b|NIGHT\b))',re.I)

INSTRUCTION=(
    '场标题、日夜/内外景、时间地点标注保留作场景信息，不登记对白或配音；如38-2日/内 客厅、时间：清晨。'
    '与对白同行时分别识别，完整保留原文；人物或旁白实际说到时间地点仍保留原句，不能把没有说话标记的场景信息擅自改成旁白。'
)
