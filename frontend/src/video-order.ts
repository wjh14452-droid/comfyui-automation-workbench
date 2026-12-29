/** Preserve the confirmed storyboard order, with unknown items after it. */
export function orderBySegments<T extends {segment_id?:string}>(items:T[], segments:{segment_id?:string}[]):T[] {
 const positions=new Map(segments.map((segment,index)=>[segment.segment_id||'',index]));
 return items.map((item,index)=>({item,index})).sort((a,b)=>{
  const ai=positions.get(a.item.segment_id||''),bi=positions.get(b.item.segment_id||'');
  if(ai!==undefined || bi!==undefined){if(ai===undefined)return 1;if(bi===undefined)return -1;if(ai!==bi)return ai-bi;}
  const natural=String(a.item.segment_id||'').localeCompare(String(b.item.segment_id||''),undefined,{numeric:true});
  return natural||a.index-b.index;
 }).map(row=>row.item);
}
