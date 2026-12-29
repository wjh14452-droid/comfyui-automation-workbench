// Labels are for display and search only. File matching continues to use the original IDs.
export function assetCaption(a:Record<string,any>,ownerName?:string,personLabel?:string):string {
  const name=String(a.name||a.title||a.asset_name||a.id||a.asset_id||'未命名资产').trim();
  const type=a.asset_type||a.type||a.category||a.kind;
  const label=String(a.character_label?.name||personLabel||'').trim();
  if(type==='CHARACTER')return label||name;
  if(type!=='LOOK')return name;
  let d=a.definition;
  if(typeof d==='string'){try{d=JSON.parse(d)}catch{d=null}}
  const owner=String(a.owner_name||ownerName||d?.character_name||d?.source_name||a.parent_asset_id||'').trim();
  if(!owner)return name;
  const stage=({EARLY:'前期日常',MIDDLE:'中期日常',LATE:'后期日常'} as Record<string,string>)[d?.daily_story_stage];
  const shown=label||owner;
  let garment=name;
  const prefix=[shown,owner].find(p=>name===p||name.startsWith(p)&&/^[\s·•：:—_-]/u.test(name.slice(p.length)));
  if(prefix)garment=name.slice(prefix.length).replace(/^[\s·•：:—_-]+/u,'');
  else if(!label&&name.includes(owner))return stage&&!name.includes(stage)?name+' · '+stage:name;
  return [shown,stage&&!garment.includes(stage)?stage:'',garment].filter(Boolean).join(' · ');
}

export function libraryVisible(a:Record<string,any>):boolean { const type=a.type||a.asset_type||a.category||a.kind||'其他'; if(type!=='PROP')return true;let d=a.definition;if(typeof d==='string'){try{d=JSON.parse(d)}catch{return true}}return d?.independent_image_required!==false; }
export function imageEligible(a:Record<string,any>):boolean{return a.available!==false&&a.prompt_status==='current'&&!a.missing?.length;}
export function missingImageRows(rows:Record<string,any>[]):Record<string,any>[] {return rows.filter(a=>libraryVisible(a)&&imageEligible(a)&&!a.candidates.length);}
export function imageRouteEnabled(mode:string|null,protocol:string,configured:boolean,route:string):boolean{return route==='fixture'?mode==='fixture':mode==='real'&&configured&&protocol===route;}

export function imageLibraryVisible(a:Record<string,any>):boolean {const type=a.type||a.asset_type||a.category||a.kind;return libraryVisible(a)&&a.available!==false&&type!=='VOICE'&&type!=='CHARACTER';}

export function groupReference(a:Record<string,any>):boolean { const type=a.type||a.asset_type||a.category||a.kind;if(type==='GROUP')return true;if(type!=='LOOK')return false;let d=a.definition;if(typeof d==='string'){try{d=JSON.parse(d)}catch{return false}}return d?.crowd_reference===true||d?.group_vehicle_asset_policy==='FIXED_GROUP_AND_VEHICLE_LOCATION_V1'; }

export function orderCharacterOutfits<T extends Record<string,any>>(rows:readonly T[]):T[] {
  const groups:T[][]=[];
  const byCharacter=new Map<string,T[]>();
  for(const row of rows){
    const type=row.type||row.asset_type||row.category||row.kind;
    const id=type==='LOOK'?row.parent_asset_id:type==='CHARACTER'?row.asset_id||row.id:null;
    if(typeof id!=='string'||!id.trim()){
      groups.push([row]);
      continue;
    }
    let group=byCharacter.get(id);
    if(!group){
      group=[];
      byCharacter.set(id,group);
      groups.push(group);
    }
    if(type==='CHARACTER')group.unshift(row);
    else group.push(row);
  }
  return groups.flat();
}
