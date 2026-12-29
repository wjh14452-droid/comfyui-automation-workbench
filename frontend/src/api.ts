export async function api(path:string, options:RequestInit={}) {
 const res = await fetch('/api/flow'+path, {...options, headers:{'Content-Type':'application/json',...(options.headers||{})}});
 let data:any; try { data=await res.json(); } catch (e:any) { if(e?.name==='AbortError')throw e; throw new Error(`服务返回了无法读取的内容（${res.status}）`); }
 if (!res.ok) { const e:any = new Error(data.error?.message || `请求失败（${res.status}）`); e.code=data.error?.code; e.status=res.status; throw e; }
 return data;
}
