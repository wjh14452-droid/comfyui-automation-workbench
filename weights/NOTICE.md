# 随工作台提供的权重

文件按各自的许可提供。下载文件本身不会改变对应模型的使用范围。工作台清单中的 SHA-256 针对文件内容。

| 文件 | 来源和作者 | 许可 |
| --- | --- | --- |
| `sttn.pth` | [STTN](https://github.com/researchmm/STTN)，Yanhong Zeng、Jianlong Fu、Hongyang Chao，ECCV 2020。上游训练权重用于连续帧修复 | [上游 MIT 许可](../addons/subtitles/third_party/STTN/LICENSE) |
| `inpainting_lama_2025jan.onnx` | [OpenCV Zoo · LaMa](https://github.com/opencv/opencv_zoo/tree/main/models/inpainting_lama)，Samsung Research | [上游 Apache 2.0 许可](../addons/subtitles/models/LaMa-LICENSE.txt) |
| `taeh3.safetensors` | [Kijai · MiniMax-H3-TAE](https://huggingface.co/Kijai/MiniMax-H3-TAE)，用于 ModelPreviewOverrideKJ 的 2D 预览 | [Apache 2.0](Apache-2.0.txt) |

原始研究论文见 [Learning Joint Spatial-Temporal Transformations for Video Inpainting](https://arxiv.org/abs/2007.10247)。去字幕模块的 OCR 权重由 `rapidocr-onnxruntime` 软件包提供。
