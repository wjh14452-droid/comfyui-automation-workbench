"""Explicit display captions and device labels. No character-name inference."""
import re

# Only the complete field label. A character quoting a panel in their own
# words, or a device with an explicit VO label, remains a spoken turn.
SYSTEM_SCREEN_LINE = re.compile(
    r'[▲△◆]*\s*(?:(?:悬浮|全息)\s*)?系统(?:面板|屏幕|光幕|界面|光字)\s*[：:][ \t]*([^\r\n]{1,300})')
DEVICE_LABEL = re.compile(
    r'机械(?:提示)?(?:音|声)|电子(?:提示音|合成音|播报音|音)|系统(?:音|电子音|机械音)|'
    r'(?:门禁|导航|叫号|广播|电梯|银行|车载|语音)系统(?:提示音?|播报)?|'
    r'(?:robotic|computer|mechanical|automated|synthetic) voice', re.I)


def panel_line(text):
    match = SYSTEM_SCREEN_LINE.fullmatch(text.strip())
    return match if match and match[1].strip() else None
