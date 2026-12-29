"""Adapt the existing local FLUX and H3 API graphs without changing them on disk."""
import copy
import hashlib


def _node(graph, *, title=None, kind=None):
    found=[(str(k),v) for k,v in graph.items() if isinstance(v,dict) and
           (title is None or v.get('_meta',{}).get('title')==title) and
           (kind is None or v.get('class_type')==kind)]
    if len(found)!=1:raise ValueError('本地工作流缺少唯一的 '+str(title or kind)+' 节点。')
    return found[0]


def _new_id(graph):
    return str(max((int(x) for x in graph if str(x).isdigit()),default=900)+1)


def is_h3_reference(graph):
    if not isinstance(graph,dict):return False
    return any(isinstance(n,dict) and n.get('class_type')=='MiniMaxH3ReferenceToVideo' for n in graph.values())


def prepare_h3(workflow,prompt,images,audios,duration=10,width=1024,height=576,request_id=''):
    graph=copy.deepcopy(workflow);_,node=_node(graph,kind='MiniMaxH3ReferenceToVideo');inputs=node.setdefault('inputs',{})
    if len(images)>6 or len(audios)>3:raise ValueError('H3参考图或参考音频数量超出已支持范围。')
    if not images:raise ValueError('H3视频需要至少一张参考图。')
    if duration!=10 or width%32 or height%32:raise ValueError('H3视频需要10秒且宽高为32的倍数。')
    frames=max(5,round(duration*24));frames+=(5-frames%17)%17
    inputs.update(prompt=prompt,width=width,height=height,length=frames)
    for key in list(inputs):
        if key.startswith(('ref_images.','ref_audios.')):del inputs[key]
    for i,name in enumerate(images):
        node_id=_new_id(graph);graph[node_id]={'class_type':'LoadImage','inputs':{'image':name}}
        inputs[f'ref_images.ref_image_{i}']=[node_id,0]
    for i,name in enumerate(audios):
        node_id=_new_id(graph);graph[node_id]={'class_type':'LoadAudio','inputs':{'audio':name}}
        trim_id=_new_id(graph);graph[trim_id]={'class_type':'TrimAudioDuration','inputs':{'audio':[node_id,0],'start_index':0.0,'duration':10.0}}
        inputs[f'ref_audios.ref_audio_{i}']=[trim_id,0]
    _,sampler=_node(graph,kind='SelfLiftH3Sampler')
    sampler['inputs']['seed']=int.from_bytes(hashlib.sha256((request_id+prompt).encode()).digest()[:8],'big')%(2**63)
    for node in graph.values():
        if isinstance(node,dict) and node.get('class_type')=='VHS_VideoCombine':node.setdefault('inputs',{})['filename_prefix']='r52/video'
    return graph


def prepare_flux(workflow,prompt,images,request_id='',width=1024,height=576,count=1):
    graph=copy.deepcopy(workflow)
    prompt_id,prompt_node=_node(graph,title='WORKBENCH_PROMPT');prompt_node['inputs']['text']=prompt
    if len(images)>2:raise ValueError('当前本地人物工作流最多支持两张参考图。')
    for i,title in enumerate(('WORKBENCH_IDENTITY','WORKBENCH_BODY')):
        if len(images)>i:
            _,node=_node(graph,title=title);node['inputs']['image']=images[i]
    def remove(titles):
        for key,node in list(graph.items()):
            if node.get('_meta',{}).get('title') in titles:del graph[key]
    current=[prompt_id,0]
    for i,titles in enumerate((('WORKBENCH_IDENTITY','WORKBENCH_IDENTITY_ENCODE','WORKBENCH_IDENTITY_REF'),
                               ('WORKBENCH_BODY','WORKBENCH_BODY_ENCODE','WORKBENCH_BODY_REF'))):
        if len(images)<=i:remove(titles);continue
        key,node=_node(graph,title=titles[2]);node['inputs']['conditioning']=current;current=[key,0]
    _,guider=_node(graph,kind='CFGGuider');guider['inputs']['positive']=current
    _,latent=_node(graph,kind='EmptyFlux2LatentImage');latent['inputs'].update(width=width,height=height,batch_size=count)
    _,scheduler=_node(graph,kind='Flux2Scheduler');scheduler['inputs'].update(width=width,height=height)
    _,noise=_node(graph,kind='RandomNoise');noise['inputs']['noise_seed']=int.from_bytes(hashlib.sha256((request_id+prompt).encode()).digest()[:8],'big')%(2**63)
    for node in graph.values():
        if isinstance(node,dict) and node.get('class_type')=='SaveImage':node.setdefault('inputs',{})['filename_prefix']='r52/image'
    return graph


def prepare_flux_inpaint(workflow,prompt,base_name,mask_name,request_id='',count=1):
    """Generate a masked outfit at native 1536; the provider composites at 2K."""
    graph=prepare_flux(workflow,prompt,[],request_id,width=1536,height=864,count=count)
    _,prompt_node=_node(graph,title='WORKBENCH_PROMPT')
    prompt_node['inputs']['text'] += ('\nOnly include accessories explicitly specified in the outfit design; '
        'do not invent jewelry, badges, brooches, or other accessories. '
        'Keep any area without a specified accessory plain and unadorned; '
        'a plain collar and plain lapels have no pins, badges or jewelry.')
    latent_id,_=_node(graph,kind='EmptyFlux2LatentImage')
    vae_id,_=_node(graph,kind='VAELoader');decode_id,_=_node(graph,kind='VAEDecode');_,save=_node(graph,kind='SaveImage')
    base_id=_new_id(graph);graph[base_id]={'class_type':'LoadImage','inputs':{'image':base_name}}
    mask_id=_new_id(graph);graph[mask_id]={'class_type':'LoadImage','inputs':{'image':mask_name}}
    graph[latent_id]={'class_type':'VAEEncodeForInpaint','inputs':{'pixels':[base_id,0],'vae':[vae_id,0],'mask':[mask_id,1],'grow_mask_by':4}}
    latent_batch=_new_id(graph);graph[latent_batch]={'class_type':'RepeatLatentBatch','inputs':{'samples':[latent_id,0],'amount':count}}
    _,sampler=_node(graph,kind='SamplerCustomAdvanced');sampler['inputs']['latent_image']=[latent_batch,0]
    save['inputs']['images']=[decode_id,0]
    return graph
