// Official published specifications, last checked 2026-10-29. These are
// references only and are not evidence of a proxy's effective limits.
const rows = {
  'gpt-6.1-sol': { context_tokens: 1050000, output_tokens: 128000, url: 'https://developers.openai.com/api/docs/models/gpt-6.1-sol' },
  'gpt-6-sol': { context_tokens: 1050000, output_tokens: 128000, url: 'https://developers.openai.com/api/docs/models/gpt-6-sol' },
  'gpt-6.1-terra': { context_tokens: 1050000, output_tokens: 128000, url: 'https://developers.openai.com/api/docs/models/gpt-6.1-terra' },
  'gpt-6-luna': { context_tokens: 1050000, output_tokens: 128000, url: 'https://developers.openai.com/api/docs/models/gpt-6-luna' },
  'gpt-4.1': { context_tokens: 1047576, output_tokens: 32768, url: 'https://developers.openai.com/api/docs/models/gpt-4.1' },
  'gpt-4.1-2025-04-14': { context_tokens: 1047576, output_tokens: 32768, url: 'https://developers.openai.com/api/docs/models/gpt-4.1' },
  'gemini-2.5-pro': { input_tokens: 1048576, output_tokens: 65536, url: 'https://ai.google.dev/gemini-api/docs/models/gemini-2.5-pro' },
  'claude-fable-5-1': { context_label:'1M', output_label:'128K', url:'https://platform.claude.com/docs/en/models/overview' },
  'claude-opus-5-5': { context_label:'1M', output_label:'128K', url:'https://platform.claude.com/docs/en/models/overview' },
  'claude-sonnet-5-5': { context_label:'1M', output_label:'128K', url:'https://platform.claude.com/docs/en/models/overview' },
  'claude-haiku-5-5': { context_label:'1M', output_label:'128K', url:'https://platform.claude.com/docs/en/models/overview' },
  'claude-sonnet-4-6': { context_label:'1M', output_label:'128K', url:'https://platform.claude.com/docs/en/models/sonnet-4-6/overview' },
  'deepseek-flash': { context_label:'1M', output_tokens:393216, url:'https://api-docs.deepseek.com/quick_start/pricing/' },
  'deepseek-v4-pro': { context_label:'1M', output_tokens:393216, url:'https://api-docs.deepseek.com/quick_start/pricing/' },
  'qwen3.8-max': { context_label:'1M', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model' },
  'qwen3.8-flash': { context_label:'1M', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model' },
  'qwen3.7-plus': { context_label:'1M', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model' },
  'qwen3.7-flash': { context_label:'1M', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model' },
  'kimi-k2.6': { context_label:'256K', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model', note:'阿里云部署规格' },
  'glm-5.2': { context_label:'1M', url:'https://www.alibabacloud.com/help/en/model-studio/text-generation-model', note:'阿里云部署规格' },
  'minimax-m2.5': { context_tokens:204800, input_tokens:196608, output_tokens:32768, url:'https://www.alibabacloud.com/help/en/model-studio/minimax-m2-5', note:'阿里云部署规格' },
};

export function officialCapacity(model) {
  if (typeof model !== 'string') return null;
  const id = model.trim().toLowerCase();
  const row = Object.hasOwn(rows, id) ? rows[id] : null;
  return row ? { model: id, ...row, checked_at: '2026-10-29' } : null;
}

export function listOfficialCapacities() {
  return Object.keys(rows).map(officialCapacity);
}
