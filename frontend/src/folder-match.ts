export interface FolderAsset {asset_id:string;name?:string;asset_type?:string;owner_name?:string;character_label?:{name?:string;gender?:string}}
export function matchFolderAsset(path:string,assets:FolderAsset[]):string|null {
 const hits:{id:string;start:number;end:number}[]=[];
 for(const asset of assets){
  const id=asset.asset_id;
  if(!id)continue;
  const escaped=id.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  const re=new RegExp('(^|[^A-Za-z0-9])('+escaped+')(?=$|[^A-Za-z0-9])','ig');
  for(const m of path.matchAll(re)){const start=(m.index||0)+m[1].length;hits.push({id,start,end:start+m[2].length});}
 }
 const outer=hits.filter(a=>!hits.some(b=>b!==a && b.start<=a.start && b.end>=a.end && (b.start<a.start||b.end>a.end)));
 const ids=Array.from(new Set(outer.map(x=>x.id)));
 if(ids.length!==1)return null;
 const current=assets.find(a=>a.asset_id===ids[0]);
 const normalize=(s:string)=>s.toLocaleLowerCase().replace(/[\s_\-·：:()（）.\[\]【】]/g,'');
 const file=path.split(/[\\/]/).pop()||'';
 const stem=file.replace(/\.(?:png|jpe?g|webp|bmp|gif)$/i,'');
 const ignoreLabel=(s:string)=>s.replace(/[（(]\s*(?:男|女|男性|女性|性别未明)\s*[）)]/gu,'');
 const own=normalize(ignoreLabel(current?.name||''));
 if(current?.asset_type==='LOOK'&&current.owner_name&&own){
  // Compare the complete exported name before substring checks. A role may
  // legitimately include a location name, e.g. 服装店店员 or 乡亲（陈家院子问账）.
  const owner=current.owner_name.trim(),label=current.character_label?.name||owner;
  const prefix=current.asset_id+'-服装-';
  const actual=normalize(ignoreLabel(stem));
  const raw=normalize(ignoreLabel(owner));
  const garment=own.startsWith(raw)?own.slice(raw.length):own;
  if([owner,label].some(role=>actual===normalize(prefix+ignoreLabel(role))+garment))return current.asset_id;
 }
 const basename=normalize(ignoreLabel(file));
 // A clearly different existing asset name in the filename needs review.
 if(own&&assets.some(a=>{
  if(a.asset_id===ids[0])return false;
  const other=normalize(ignoreLabel(a.name||''));
  return other.length>=2&&other!==own&&!own.includes(other)&&!other.includes(own)&&basename.includes(other);
 }))return null;
 return ids[0];
}
