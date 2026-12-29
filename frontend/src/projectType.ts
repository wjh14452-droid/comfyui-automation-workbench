export function projectTypeLabel(project: {project_type?: string | null}): string {
  if (project.project_type === 'domestic') return '国内 · 中文对白';
  if (project.project_type === 'overseas') return '海外 · 英文对白';
  return '类型未设置';
}
