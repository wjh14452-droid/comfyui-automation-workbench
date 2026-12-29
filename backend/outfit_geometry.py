"""Clothing mask geometry; no story validation or generative decisions."""
import re
from PIL import Image,ImageChops,ImageDraw,ImageFilter

CLOTHES=(4,5,6,7,8,9,10,17)
def _labels(image,selected):
    table=[255 if i in selected else 0 for i in range(256)]
    return image.point(table,mode='L')

def wide_silhouette(prompt):
    """Choose a larger paint area for explicit voluminous garment descriptions."""
    return bool(re.search(r'(?i)\b(?:wedding\s+(?:dress|gown)|bridal\s+gown|ball\s*gown|full\s+skirt|voluminous\s+(?:skirt|gown)|wide[- ]skirt|a[- ]line\s+(?:gown|dress))\b|婚纱|婚服|蓬蓬裙|大裙摆|宽裙|拖尾礼服',str(prompt)))

def make_mask(labels,wide=False,face_box=None,hair_mask=None,skin_mask=None):
    labels=labels.convert('L');width,height=labels.size
    clothes=_labels(labels,CLOTHES);bbox=clothes.getbbox()
    if not bbox or clothes.histogram()[255]<100:raise ValueError('未识别到可换装的衣服区域。')
    mask=clothes.filter(ImageFilter.MaxFilter(13))
    # The model should be able to replace an existing narrow outfit by a wider skirt.
    if wide:
        left,top,right,bottom=bbox;centre=(left+right)//2;half=max(1,(right-left)//2)
        waist=top+int((bottom-top)*.39);bottom=min(height-1,bottom+max(4,height//100))
        polygon=[(centre-int(half*1.25),max(0,top-24)),(centre+int(half*1.25),max(0,top-24)),
                 (centre+int(half*1.35),waist),(centre+int(half*2.7),bottom),
                 (centre-int(half*2.7),bottom),(centre-int(half*1.35),waist)]
        ImageDraw.Draw(mask).polygon(polygon,fill=255)
    mask=mask.filter(ImageFilter.GaussianBlur(12 if wide else 7))
    # Protect the actual face bounds rather than the semantic neck/collar region.
    protect=(hair_mask.convert('L') if hair_mask is not None else _labels(labels,(2,) if face_box is not None else (2,11))).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(1))
    if face_box is not None:
        x0,y0,x1,y1=map(int,face_box);pad=max(3,int((x1-x0)*.07))
        face=Image.new('L',(width,height));ImageDraw.Draw(face).ellipse((x0-pad,y0-pad,x1+pad,y1+pad),fill=255)
        protect=ImageChops.lighter(protect,face.filter(ImageFilter.GaussianBlur(4)))
    if not wide:
        skin=skin_mask.convert('L') if skin_mask is not None else _labels(labels,(12,13,14,15))
        protect=ImageChops.lighter(protect,skin.filter(ImageFilter.GaussianBlur(0.7)))
    return ImageChops.subtract(mask,protect)
