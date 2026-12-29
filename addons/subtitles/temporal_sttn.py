from __future__ import annotations

import hashlib
from collections import deque
from pathlib import Path
import sys

import cv2
import numpy as np


INPUT_WIDTH = 432
INPUT_HEIGHT = 240
WEIGHTS_SHA256 = '25b0c2c30042d82efd1893bd42ec726764262d94115393a1718f8d65d2a7817b'
ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT / 'third_party' / 'STTN'
WEIGHTS = ROOT / 'models' / 'sttn.pth'
OPTION = 'STTN 连续帧修复'


def available():
    from importlib.util import find_spec

    return (REPOSITORY / 'model' / 'sttn.py').is_file() and WEIGHTS.is_file() and find_spec('torch') is not None


def start(device):
    if not available():
        raise RuntimeError('需要 STTN 权重和 PyTorch 运行时。请先按 README 安装去字幕组件。')
    return TemporalSTTN(REPOSITORY, WEIGHTS, device)


class TemporalSTTN:
    """Run the upstream STTN model on overlapping windows from one shot."""

    def __init__(self, repository, weights, device='cpu'):
        import torch

        self.torch = torch
        self.device = torch.device(device)
        if self.device.type == 'cuda':
            if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < 5 * 1024**3:
                raise RuntimeError('STTN 需要至少 5 GiB 可用显存，或使用 CPU。')
        else:
            torch.set_num_threads(6)
        with Path(weights).open('rb') as checkpoint:
            if hashlib.file_digest(checkpoint, 'sha256').hexdigest() != WEIGHTS_SHA256:
                raise ValueError('STTN 权重校验失败。')
        sys.path.insert(0, str(Path(repository).resolve(strict=True)))
        try:
            from model.sttn import InpaintGenerator
        finally:
            sys.path.pop(0)

        state = torch.load(weights, map_location='cpu', weights_only=True)
        self.model = InpaintGenerator(init_weights=False)
        self.model.load_state_dict(state['netG'])
        self.model.eval().to(self.device)

    def predict(self, patches, masks, check_cancel=lambda: None):
        """Get filled BGR patches at 432×240; zero masks supply clean context."""
        torch = self.torch
        size = (INPUT_WIDTH, INPUT_HEIGHT)
        pixels = np.stack([cv2.resize(p, size, interpolation=cv2.INTER_AREA)[:, :, ::-1] for p in patches])
        binary = np.stack([cv2.resize(m, size, interpolation=cv2.INTER_AREA) > 0 for m in masks])
        active = [i for i, mask in enumerate(binary) if np.any(mask)]
        predictions = {}
        if not active:
            return predictions

        count = len(patches)
        totals = np.zeros((count, INPUT_HEIGHT, INPUT_WIDTH, 3), dtype=np.float32)
        weights = np.zeros(count, dtype=np.float32)
        with torch.inference_mode():
            inputs = torch.from_numpy(pixels).permute(0, 3, 1, 2).to(self.device, torch.float32).div_(127.5).sub_(1)
            hidden = torch.from_numpy(binary[:, None]).to(self.device, torch.float32)
            features = self.model.encoder(inputs * (1 - hidden))
            # The windows overlap so a boundary cannot switch the fill abruptly.
            for center in range(active[0], active[-1] + 1, 3):
                check_cancel()
                local = list(range(max(0, center-4), min(count, center+5)))
                if not any(np.any(binary[i]) for i in local):
                    continue
                references = [i for i in range(0, count, 3) if i not in local]
                references.sort(key=lambda i: (np.any(binary[i]), abs(i-center)))
                indexes = local + references[:3]
                latent = self.model.infer(features[indexes], hidden[indexes])
                filled = torch.tanh(self.model.decoder(latent[:len(local)]))
                filled = filled.permute(0, 2, 3, 1).mul(127.5).add(127.5).cpu().numpy()
                for pos, i in enumerate(local):
                    if np.any(binary[i]):
                        weight = 5 - abs(i-center)
                        totals[i] += filled[pos, :, :, ::-1] * weight
                        weights[i] += weight
        for i in active:
            if not weights[i]:
                raise RuntimeError('STTN 未覆盖需要修补的字幕帧。')
            predictions[i] = np.clip(totals[i] / weights[i] + .5, 0, 255).astype(np.uint8)
        return predictions

    def render(self, frames, video, regions, check_cancel):
        """Process bounded, overlapping groups and flush before a hard cut."""
        context = 8
        core_size = 32
        leading = []
        pending = deque()
        previous = None
        crop = crop_box([r.bounds(video.width, video.height) for r in regions], video.width, video.height)

        def flush(count):
            nonlocal leading
            window = leading + list(pending)
            start = len(leading)
            stop = start + count
            repaired = self.repair_window(window, start, stop, video, regions, crop, check_cancel)
            for j in range(start, stop):
                timing, timestamp, original = window[j]
                yield timing, timestamp, repaired.get(j, original), int(j in repaired), 0
                pending.popleft()
            leading = window[max(0, stop-context):stop]

        for timing, timestamp, image in frames:
            check_cancel()
            view = cv2.resize(image[:max(1, image.shape[0]*2//3)], (48, 40), interpolation=cv2.INTER_AREA)
            if previous is not None:
                diff = cv2.absdiff(previous, view).max(axis=2)
                if diff.mean() > 30 and np.mean(diff > 36) > .58:
                    yield from flush(len(pending))
                    leading = []
            previous = view
            pending.append((timing, timestamp, image))
            if len(pending) >= core_size + context:
                yield from flush(core_size)
        if pending:
            yield from flush(len(pending))

    def repair_window(self, window, start, stop, video, regions, crop, check_cancel):
        from cleanup import text_mask

        first, last = window[start][1], window[stop-1][1]
        if not any(r.start <= last + 1e-7 and r.end > first + 1e-7 for r in regions):
            return {}
        regions = [r for r in regions if r.start <= window[-1][1] + 1e-7 and r.end > window[0][1] + 1e-7]
        boxes = [r.bounds(video.width, video.height) for r in regions]
        left, top, right, bottom = crop
        patches = [image[top:bottom, left:right].copy() for _, _, image in window]
        masks = [np.zeros(patch.shape[:2], dtype='uint8') for patch in patches]
        for region, (x0, y0, x1, y1) in zip(regions, boxes, strict=True):
            box = np.s_[y0-top:y1-top, x0-left:x1-left]
            indexes = [i for i, (_, stamp, _) in enumerate(window) if region.start <= stamp + 1e-7 < region.end]
            detected = [text_mask(patches[i][box], region.halo) if region.mode == 'text'
                        else np.full(patches[i][box].shape[:2], 255, np.uint8) for i in indexes]
            for k, i in enumerate(indexes):
                nearby = detected[max(0, k-2):k+3]
                consensus = (np.count_nonzero(nearby, axis=0) >= max(2, len(nearby)//2))
                masks[i][box] |= np.where(consensus | (detected[k] > 0), 255, 0).astype(np.uint8)

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        expanded = [cv2.dilate(mask, kernel) for mask in masks]
        predictions = self.predict(patches, expanded, check_cancel)
        filled = {}
        for i, prediction in predictions.items():
            fill = cv2.resize(prediction, (right-left, bottom-top), interpolation=cv2.INTER_CUBIC)
            filled[i] = np.where((expanded[i] > 0)[:, :, None], fill, patches[i])
        results = {}
        for i in range(start, stop):
            check_cancel()
            if i not in filled:
                continue
            fill = stabilize_patch(i, patches, masks, filled)
            distance = cv2.distanceTransform(np.uint8(masks[i] == 0), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
            opacity = np.clip(1-distance/4, 0, 1).astype(np.float32)[:, :, None]
            original = patches[i]
            composite = np.uint8(original + (fill.astype(np.float32)-original) * opacity + .5)
            output = window[i][2].copy()
            output[top:bottom, left:right] = composite
            results[i] = output
        return results


def crop_box(boxes, width, height):
    min_x = min(box[0] for box in boxes)
    min_y = min(box[1] for box in boxes)
    max_x = max(box[2] for box in boxes)
    max_y = max(box[3] for box in boxes)
    aspect = INPUT_WIDTH / INPUT_HEIGHT
    crop_width = min(width, max(INPUT_WIDTH, max_x-min_x+112, round((max_y-min_y+86)*aspect)))
    crop_height = min(height, max(INPUT_HEIGHT, max_y-min_y+86, round(crop_width/aspect)))
    left = max(0, min(width-crop_width, (min_x+max_x-crop_width)//2))
    top = max(0, min(height-crop_height, (min_y+max_y-crop_height)//2-34))
    return left, top, left+crop_width, top+crop_height


def stabilize_patch(index, originals, masks, filled):
    # Measure motion using the original background around the caption. Reuse
    # neighbouring predictions only where their aligned colors are consistent.
    current = filled[index].astype(np.float32)
    mask = masks[index]
    h, w = mask.shape
    yy, xx = np.mgrid[:h, :w].astype(np.float32)
    gray = cv2.inpaint(cv2.cvtColor(originals[index], cv2.COLOR_BGR2GRAY), mask, 4, cv2.INPAINT_NS)
    accum = current.copy()
    weights = np.ones((h, w), np.float32)
    for neighbor in (index-2,index-1,index+1,index+2):
        if neighbor not in filled:
            continue
        mask_b = masks[neighbor]
        overlap = cv2.countNonZero(cv2.bitwise_and(mask, mask_b))
        if overlap < .56*cv2.countNonZero(cv2.bitwise_or(mask, mask_b)):
            continue
        gray_b = cv2.inpaint(cv2.cvtColor(originals[neighbor], cv2.COLOR_BGR2GRAY), mask_b, 4, cv2.INPAINT_NS)
        flow = cv2.calcOpticalFlowFarneback(gray, gray_b, None, .5, 3, 19, 2, 7, 1.5, 0)
        for axis in (0, 1):
            flow[:, :, axis] = cv2.inpaint(np.ascontiguousarray(flow[:, :, axis]), mask, 4, cv2.INPAINT_NS)
        x, y = xx+flow[:, :, 0], yy+flow[:, :, 1]
        aligned = cv2.remap(filled[neighbor], x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        drift = np.abs(current-aligned).mean(axis=2)
        weight = np.clip(1-drift/52, 0, 1) * (.80 if abs(index-neighbor) == 1 else .34)
        accum += aligned * weight[:, :, None]
        weights += weight
    return accum / weights[:, :, None]
