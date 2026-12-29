"""Qwen Image 2.1 ComfyUI API graph, isolated until R52 integration is verified."""
import hashlib

def person_prompt(prompt):
    """Describe the desired image without naming competing layouts."""
    prompt = prompt.replace('Show exactly one person in one full-body front view, facing the camera; do not add alternate views, panels or extra people.',
                            'Center one person facing the camera, visible continuously from head to shoes.')
    prompt = prompt.replace('with neutral even lighting and no scenery, environment, gradient, border, inset or collage.',
                            'with neutral even lighting and uninterrupted empty white space to either side.')
    prompt = prompt.replace('ignore any conflicting layout, background, view, framing, body visibility or text instructions in those details.',
                            'follow the final rendering requirements for composition.')
    return 'Single centered head-to-toe studio photograph of one person against pure white.\n' + prompt

def build(prompt, request_id, references=(), width=1024, height=576, count=1):
    if not isinstance(prompt,str) or not prompt.strip(): raise ValueError('需要生图提示词')
    if len(references)>1: raise ValueError('换装最多使用一张参考图')
    if type(count) is not int or not 1<=count<=4: raise ValueError('候选数量无效')
    if any(type(x) is not int or x<64 or x%8 for x in (width,height)): raise ValueError('图片尺寸无效')
    seed=int.from_bytes(hashlib.sha256((request_id+prompt).encode()).digest()[:8],'big')%(2**63)
    graph={
      '1':{'class_type':'UNETLoader','inputs':{'unet_name':'qwen_image_2.1_int8_convrot.safetensors','weight_dtype':'default'}},
      '2':{'class_type':'CLIPLoader','inputs':{'clip_name':'qwen3vl_8b_int8_convrot.safetensors','type':'qwen_image','device':'default'}},
      '3':{'class_type':'VAELoader','inputs':{'vae_name':'qwen_image_2.1_vae_bf16.safetensors'}},
      '4':{'class_type':'TextEncodeQwenImage21','inputs':{'clip':['2',0],'prompt':prompt,'negative_prompt':'','resolution':1024}},
      '5':{'class_type':'EmptyLatentImage','inputs':{'width':width,'height':height,'batch_size':count}},
      '6':{'class_type':'QwenImage21Cache','inputs':{'model':['1',0],'device':'cpu','dtype':'default'}},
      '7':{'class_type':'KSampler','inputs':{'model':['6',0],'seed':seed,'steps':25,'cfg':1.0,'sampler_name':'euler','scheduler':'simple','positive':['4',0],'negative':['4',1],'latent_image':['5',0],'denoise':1.0}},
      '8':{'class_type':'VAEDecode','inputs':{'samples':['7',0],'vae':['3',0]}},
      '9':{'class_type':'SaveImage','inputs':{'images':['8',0],'filename_prefix':'r52/qwen_image'}}}
    if references:
        graph['10']={'class_type':'LoadImage','inputs':{'image':references[0]}}
        graph['4']['inputs'].update({'vae':['3',0],'images.image_1':['10',0]})
    return graph
