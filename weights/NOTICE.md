# 随工作台提供的权重

文件按各自的许可提供。下载文件本身不会改变对应模型的使用范围。工作台清单中的 SHA-256 针对文件内容。

| 文件 | 来源和作者 | 许可 |
| --- | --- | --- |
| `sttn.pth` | [STTN](https://github.com/researchmm/STTN)，Yanhong Zeng、Jianlong Fu、Hongyang Chao，ECCV 2020。上游训练权重用于连续帧修复 | [上游 MIT 许可](../addons/subtitles/third_party/STTN/LICENSE) |
| `inpainting_lama_2025jan.onnx` | [OpenCV Zoo · LaMa](https://github.com/opencv/opencv_zoo/tree/main/models/inpainting_lama)，Samsung Research | [上游 Apache 2.0 许可](../addons/subtitles/models/LaMa-LICENSE.txt) |
| `taeh3.safetensors` | [Kijai · MiniMax-H3-TAE](https://huggingface.co/Kijai/MiniMax-H3-TAE)，用于 ModelPreviewOverrideKJ 的 2D 预览 | [Apache 2.0](Apache-2.0.txt) |
| `qwen3vl_8b_int8_convrot.safetensors` | [Comfy-Org · Qwen3-VL](https://huggingface.co/Comfy-Org/Qwen3-VL)，8B 文本编码器。Release 提供 5 个按原字节顺序切分的分卷，合并后文件内容不变 | [Apache 2.0](Apache-2.0.txt) |
| `minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors` | [LBH-123-AI · 3D v1 放大器](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler)，安装时按原工作流文件名保存，内容不变 | [Apache 2.0](Apache-2.0.txt) |

原始研究论文见 [Learning Joint Spatial-Temporal Transformations for Video Inpainting](https://arxiv.org/abs/2007.10247)。去字幕模块的 OCR 权重由 `rapidocr-onnxruntime` 软件包提供。

## 由模型发布方提供的其他文件

[模型清单](catalog.json) 记录了与随附工作流相符的文件名、字节数、SHA-256 和发布版本。用于核对或在授权范围内从上游获取。以上组件的许可不涵盖下列模型。

- [Qwen Image 2.1](https://huggingface.co/Comfy-Org/Qwen-Image-2.1) 的主模型与 VAE 适用 [Qwen 研究许可](https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE)。该许可限非商业研究或评估，商业用途需要另行授权。
- [MiniMax H3](https://huggingface.co/Comfy-Org/MiniMax-H3) 的主模型、配套编码器和音视频 VAE 请阅读 [社区许可与使用政策](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE)。社区许可排除欧盟、英国、韩国和美国，且另有商业与再分发条件。
- [LightX2V 加速 LoRA 的 ComfyUI 转换版本](https://huggingface.co/Kijai/MiniMax-H3_comfy) 用于 H3。请核对[原模型](https://huggingface.co/lightx2v/Minimax-h3-Turbo)及基础模型的使用条款。
