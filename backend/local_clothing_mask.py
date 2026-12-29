"""Run in the configured local Comfy Python; never downloads models or sends requests."""
from pathlib import Path
import sys
from PIL import Image,ImageOps
import torch
import torch.nn.functional as F
from transformers import AutoImageProcessor,AutoModelForSemanticSegmentation
from outfit_geometry import make_mask

def main(source,model_dir,base_path,mask_path,mode='regular'):
    model_dir=Path(model_dir)
    for filename in ('config.json','preprocessor_config.json','model.safetensors','face_detector.onnx'):
        if not (model_dir/filename).is_file():raise ValueError('本地服装分割模型未就绪。')
    with Image.open(source) as image:
        image=ImageOps.contain(ImageOps.exif_transpose(image).convert('RGB'),(1536,864),Image.Resampling.LANCZOS)
    base=Image.new('RGB',(1536,864),'white');base.paste(image,((1536-image.width)//2,(864-image.height)//2));base.save(base_path)
    import insightface,numpy as np,cv2
    detector=insightface.model_zoo.get_model(str(model_dir/'face_detector.onnx'),providers=['CPUExecutionProvider'])
    detector.prepare(ctx_id=-1,input_size=(640,640),det_thresh=.30)
    faces,_=detector.detect(np.asarray(base)[:,:,::-1])
    if faces is None or len(faces)==0:raise ValueError('未检测到正面人物面部，未提交换装。')
    face=max(faces,key=lambda row:(row[2]-row[0])*(row[3]-row[1]))[:4]
    processor=AutoImageProcessor.from_pretrained(model_dir,local_files_only=True)
    model=AutoModelForSemanticSegmentation.from_pretrained(model_dir,local_files_only=True).eval()
    with torch.no_grad():
        logits=model(**processor(images=base,return_tensors='pt')).logits
        labels=F.interpolate(logits,size=(864,1536),mode='bilinear',align_corners=False).argmax(1)[0]
    indices=labels.numpy().astype('uint8');hair=indices==2
    # Discard light clothing falsely included in a dark-hair mask while keeping
    # the complete model mask when the hair is light or not well sampled.
    lab=cv2.cvtColor(np.asarray(base),cv2.COLOR_RGB2LAB).astype('float32')
    seed=hair.copy();seed[min(seed.shape[0],int(face[3])):,:]=False
    if int(seed.sum())>=100:
        centre=np.median(lab[seed],axis=0);distance=np.linalg.norm(lab-centre,axis=2)
        sample=distance[seed];median=float(np.median(sample));mad=float(np.median(np.abs(sample-median)))
        if centre[0]<115:
            limit=min(80,max(45,median+3*mad));hair=hair & (distance<=limit)
            hair=cv2.morphologyEx(hair.astype('uint8'),cv2.MORPH_CLOSE,np.ones((3,3),np.uint8)).astype(bool)
    # Segmentation sometimes includes dark trousers beside fingers as skin. Use
    # the detected face as a colour reference to let the model repaint that
    # spill, while retaining the original hand pixels where they match skin.
    skin=np.isin(indices,(12,13,14,15));x0,y0,x1,y1=map(int,face)
    face_samples=np.zeros_like(skin);face_samples[max(0,y0):min(skin.shape[0],y1),max(0,x0):min(skin.shape[1],x1)]=True
    face_samples &= indices==11
    if int(face_samples.sum())>=30 and int(skin.sum())>=30:
        centre=np.median(lab[face_samples],axis=0);distance=np.linalg.norm(lab-centre,axis=2)
        limit=min(75,max(45,float(np.percentile(distance[face_samples],95))*2.5))
        refined=skin & (distance<=limit)
        if int(refined.sum())>=int(skin.sum())*.35:skin=refined
    mask=make_mask(Image.fromarray(indices),wide=(mode=='wide'),face_box=face,hair_mask=Image.fromarray(hair.astype('uint8')*255),skin_mask=Image.fromarray(skin.astype('uint8')*255))
    rgba=Image.new('RGBA',mask.size,(255,255,255,255));rgba.putalpha(ImageOps.invert(mask));rgba.save(mask_path)

if __name__=='__main__':main(*sys.argv[1:])
