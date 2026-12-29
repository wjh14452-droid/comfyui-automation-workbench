import type { MediaSettings } from './media-api';

export function mediaReadiness(settings: MediaSettings, textOffline: boolean): string[] {
  const mode = settings.effective_mode || settings.mode;
  if (mode !== (textOffline ? 'fixture' : 'real'))
    return ['图片和视频接口模式与文本模式不同；文本可继续，媒体阶段会暂停。'];
  if (mode === 'fixture') return [];
  const missing: string[] = [];
  if (!settings.image?.configured) missing.push('图片接口未配置');
  if (!settings.video?.configured) missing.push('视频接口未配置');
  return missing.length ? [missing.join('、') + '；文本可继续，媒体阶段会暂停。'] : [];
}
