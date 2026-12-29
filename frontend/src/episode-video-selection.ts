type Row = Record<string, any>;

export function remainingEpisodeSegments(segments:Row[], items:Row[]):string[] {
 const unavailable=new Set(items.filter(v=>['QUEUED','RUNNING','UNKNOWN'].includes(v.status)||(v.status==='SUCCEEDED'&&!v.stale&&(v.url||v.output?.url))).map(v=>v.segment_id));
 return [...new Set(segments.filter(s=>s.ready&&!unavailable.has(s.segment_id)).map(s=>s.segment_id))];
}
