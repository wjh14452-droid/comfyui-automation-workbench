from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.local_companions import STTN
sys.path.insert(0,str(STTN))
from batch import Plan, ReviewedPlans, Source, run_batch
from cleanup import Cancelled, DetailInpainting, LAMA_FILE, Region, check_cancel, inspect, process, repair, scan_subtitles, seek_frame, suggest_regions
from temporal_sttn import OPTION as TEMPORAL_OPTION, available as temporal_available, start as start_temporal


BLUE = '#245bc9'
INK = '#182742'
MUTED = '#53647d'
SURFACE = '#f4f7fc'
MODES = {'识别字形（白字／黄字）': 'text', '整框修复（其他样式）': 'region'}
VIEWS = ('原画／选框', '蒙版', '修复预览')
DETAIL_MODES = ('快速修复', '加速精修', '逐帧精修')
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / 'data' / 'subtitle-exports'
VIDEO_FILETYPES = [('视频', '*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.ts'), ('所有文件', '*.*')]


class Desk:
    def __init__(self, window):
        self.window = window
        self.device = 'cuda' if os.getenv('SUBTITLE_DEVICE') == 'cuda' else 'cpu'
        self.temporal_ready = temporal_available()
        window.title(f'去字幕 · {"STTN 连续帧修复" if self.temporal_ready else "批量验收版"} · {"GPU" if self.device == "cuda" else "CPU"}')
        window.geometry('1120x770')
        window.minsize(900, 640)
        window.configure(bg=SURFACE)
        style = ttk.Style(window)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background=SURFACE)
        style.configure('TLabel', background=SURFACE, foreground=INK)
        style.configure('Muted.TLabel', foreground=MUTED)
        style.configure('Action.TButton', background=BLUE, foreground='white', padding=(12, 7))
        style.map('Action.TButton', background=[('disabled', '#a6b3c8'), ('active', '#194599')])
        style.configure('TButton', padding=(9, 5))

        self.video = self.frame = self.photo = self.bounds = None
        self.source = None
        self.plan_cache = ReviewedPlans()
        self.regions = []
        self.draft = self.anchor = self.clean = self.alternate = self.seek_token = None
        self.timestamp = 0.0
        self.references = {}
        self.ocr = None
        self.detail_result = None
        self.cancel = None
        self.events = queue.Queue()
        self.busy = False
        self.close_pending = False
        self.batch_count = 0
        self.review_slot = None

        self.info = tk.StringVar(value='打开 MP4、MOV 或 MKV 开始')
        self.status = tk.StringVar(value='')
        self.position = tk.StringVar(value='00:00.00')
        self.mode = tk.StringVar(value=next(iter(MODES)))
        self.view = tk.StringVar(value=VIEWS[0])
        self.begin = tk.StringVar(value='0.00')
        self.end = tk.StringVar(value='0.00')
        self.halo = tk.StringVar(value='5')
        self.clean_label = tk.StringVar(value='未选干净帧')
        lama_enabled = LAMA_FILE.is_file() and (self.device == 'cpu' or not self.temporal_ready)
        self.detail_modes = DETAIL_MODES if lama_enabled else DETAIL_MODES[:1]
        if self.temporal_ready:
            self.detail_modes += (TEMPORAL_OPTION,)
        default_detail = DETAIL_MODES[1] if lama_enabled else DETAIL_MODES[0]
        if TEMPORAL_OPTION in self.detail_modes:
            default_detail = TEMPORAL_OPTION
        self.detail = tk.StringVar(value=default_detail)
        self.batch_status = tk.StringVar(value='')

        top = ttk.Frame(window, padding=(20, 14, 20, 10))
        top.pack(fill='x')
        ttk.Label(top, text='去字幕', font=('Microsoft YaHei UI', 21, 'bold')).pack(side='left')
        self.open_button = ttk.Button(top, text='打开视频', style='Action.TButton', command=self.open)
        self.open_button.pack(side='right')
        self.batch_button = ttk.Button(top, text='批量去字幕', command=self.start_batch)
        self.batch_button.pack(side='right', padx=(0, 7))
        ttk.Label(top, textvariable=self.info, style='Muted.TLabel').pack(side='left', padx=19)

        body = ttk.Frame(window, padding=(20, 0, 20, 8))
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 18))
        canvas = self.canvas = tk.Canvas(left, background='#10182a', highlightthickness=0, cursor='crosshair')
        canvas.pack(fill='both', expand=True)
        canvas.create_text(45, 45, anchor='nw', text='打开视频后，在画面上拖出字幕选框', fill='#d6e1f4', font=('Microsoft YaHei UI', 12))
        for event, callback in [('<Configure>', self.redraw), ('<ButtonPress-1>', self.drag_start),
                                ('<B1-Motion>', self.drag_move), ('<ButtonRelease-1>', self.drag_end)]:
            canvas.bind(event, callback)
        controls = ttk.Frame(left, padding=(0, 7, 0, 0))
        controls.pack(fill='x')
        self.slider = ttk.Scale(controls, from_=0, to=1, command=self.on_seek)
        self.slider.pack(side='left', fill='x', expand=True)
        ttk.Label(controls, textvariable=self.position, width=12, anchor='center').pack(side='left')
        preview = ttk.Combobox(controls, values=VIEWS, textvariable=self.view, state='readonly', width=13)
        preview.pack(side='right')
        preview.bind('<<ComboboxSelected>>', self.redraw)

        panel = ttk.Frame(body, width=324)
        panel.grid(row=0, column=1, sticky='nsew')
        ttk.Label(panel, text='修复画面字幕', font=('Microsoft YaHei UI', 15, 'bold')).pack(anchor='w', pady=(2, 6))
        ttk.Label(panel, text='拖框或识别当前帧，再设字幕出现的时间。', style='Muted.TLabel').pack(anchor='w', pady=(0, 9))
        detect = ttk.Frame(panel)
        detect.pack(fill='x', pady=(0, 10))
        ttk.Button(detect, text='识别当前帧', command=self.detect).pack(side='left', fill='x', expand=True, padx=(0, 4))
        ttk.Button(detect, text='扫描字幕区间', command=self.scan).pack(side='left', fill='x', expand=True)
        times = ttk.Frame(panel)
        times.pack(fill='x', pady=3)
        for col, variable, label in [(0, self.begin, '开始（秒）'), (1, self.end, '结束（秒）')]:
            ttk.Label(times, text=label).grid(row=0, column=col, sticky='w', padx=(0, 10))
            field = ttk.Entry(times, textvariable=variable, width=13)
            field.grid(row=1, column=col, sticky='w', padx=(0, 10), pady=(1, 3))
            field.bind('<Return>', self.redraw)
            ttk.Button(times, text='用当前时间', command=lambda v=variable: self.set_time(v)).grid(row=2, column=col, sticky='w', padx=(0, 10))
        ttk.Combobox(panel, textvariable=self.mode, values=tuple(MODES), state='readonly').pack(fill='x', pady=(10, 4))
        extra = ttk.Frame(panel)
        extra.pack(fill='x', pady=(3, 5))
        ttk.Label(extra, text='描边扩展（像素）').pack(side='left')
        ttk.Spinbox(extra, textvariable=self.halo, from_=0, to=30, width=5).pack(side='right')
        ref = ttk.Frame(panel)
        ref.pack(fill='x', pady=(0, 5))
        ttk.Button(ref, text='设干净帧', command=self.mark_clean).pack(side='left')
        ttk.Button(ref, text='清空', command=self.clear_clean).pack(side='left', padx=3)
        ttk.Label(ref, textvariable=self.clean_label, style='Muted.TLabel').pack(side='right')
        region_controls = ttk.Frame(panel)
        region_controls.pack(fill='x', pady=3)
        ttk.Button(region_controls, text='添加选区', command=self.add).pack(side='left')
        ttk.Button(region_controls, text='更新选中', command=lambda: self.add(update=True)).pack(side='left', padx=4)
        ttk.Button(region_controls, text='移除', command=self.remove).pack(side='right')
        self.listbox = tk.Listbox(panel, height=5, relief='flat', borderwidth=0, highlightthickness=1,
                                  highlightbackground='#c5d1e3', foreground=INK, font=('Microsoft YaHei UI', 10),
                                  selectbackground=BLUE, exportselection=False)
        self.listbox.pack(fill='both', expand=True, pady=(5, 8))
        self.listbox.bind('<<ListboxSelect>>', self.select)

        detail_tools = ttk.Frame(panel)
        detail_tools.pack(fill='x', pady=(0, 3))
        ttk.Combobox(detail_tools, textvariable=self.detail, width=12,
                     values=self.detail_modes, state='readonly').pack(side='left')
        ttk.Button(detail_tools, text='精修当前帧', command=self.detail_preview,
                   state='normal' if LAMA_FILE.is_file() else 'disabled').pack(side='right')

        self.burn_button = ttk.Button(panel, text='导出去字幕视频', style='Action.TButton', command=lambda: self.export(True))
        self.burn_button.pack(fill='x', pady=(5, 5))
        self.soft_button = ttk.Button(panel, text='仅删除独立字幕轨', command=lambda: self.export(False))
        self.soft_button.pack(fill='x')
        self.save_button = ttk.Button(panel, text='保存已核对选区', command=self.save_current_plan)
        self.save_button.pack(fill='x', pady=(5, 0))
        self.review_buttons = ttk.Frame(panel)
        ttk.Button(self.review_buttons, text='批准画面', style='Action.TButton', command=lambda: self.approve('hard')).pack(side='left')
        self.review_soft = ttk.Button(self.review_buttons, text='仅去字幕轨', command=lambda: self.approve('soft'))
        self.review_soft.pack(side='left', padx=4)
        ttk.Button(self.review_buttons, text='跳过', command=lambda: self.approve(None)).pack(side='right')

        ttk.Label(window, textvariable=self.batch_status, padding=(20, 0, 20, 3), style='Muted.TLabel').pack(fill='x')

        foot = ttk.Frame(window, padding=(20, 0, 20, 14))
        foot.pack(fill='x')
        self.bar = ttk.Progressbar(foot, maximum=1, length=170)
        self.bar.pack(side='left', padx=(0, 10))
        ttk.Label(foot, textvariable=self.status, style='Muted.TLabel').pack(side='left', fill='x', expand=True)
        self.cancel_button = ttk.Button(foot, text='取消处理', command=self.cancel_export, state='disabled')
        self.cancel_button.pack(side='right')
        window.protocol('WM_DELETE_WINDOW', self.close)
        window.after(95, self.collect)
        self.button_state()

    def button_state(self):
        idle = not (self.busy or self.batch_count)
        self.open_button.configure(state='normal' if idle else 'disabled')
        self.batch_button.configure(state='normal' if idle else 'disabled')
        self.burn_button.configure(state='normal' if self.video and idle else 'disabled')
        self.soft_button.configure(state='normal' if self.video and self.video.subtitle_count and idle else 'disabled')
        self.save_button.configure(state='normal' if self.video and idle else 'disabled')
        self.cancel_button.configure(state='normal' if self.cancel else 'disabled')
        if self.review_slot:
            self.review_soft.configure(state='normal' if self.video and self.video.subtitle_count else 'disabled')
            if not self.review_buttons.winfo_manager():
                self.review_buttons.pack(fill='x', pady=(4, 0), before=self.burn_button)
        else:
            self.review_buttons.pack_forget()

    def open(self):
        path = filedialog.askopenfilename(filetypes=VIDEO_FILETYPES)
        if path:
            self.begin_work('正在打开视频并查找已核对选区')
            self.start_thread(lambda: self.read_video(path), 'opened')

    def read_video(self, path):
        source = Source.read(path)
        video = inspect(source.path)
        plan = self.plan_cache.get(source, video)
        stamp, frame = seek_frame(video, 0)
        source.check()
        return source, video, stamp, frame, plan

    def load(self, path):
        try:
            self.show_video(*self.read_video(path))
        except Exception as exc:
            messagebox.showerror('打开失败', str(exc))

    def show_video(self, source, video, stamp, frame, plan=None, *, candidates=()):
        self.source = source
        self.video, self.timestamp, self.frame = video, stamp, frame
        self.regions = list(plan.regions if plan else candidates)
        self.references.clear()
        self.draft = None
        self.detail_result = None
        self.clean = None
        self.alternate = None
        self.clean_label.set('未选干净帧')
        self.begin.set('0.000')
        self.end.set(f'{video.duration:.3f}')
        self.slider.configure(to=max(0.0, video.duration - .001))
        self.slider.set(stamp)
        if self.seek_token is not None:
            self.window.after_cancel(self.seek_token)
            self.seek_token = None
        mins, secs = divmod(stamp, 60)
        self.position.set(f'{int(mins):02d}:{secs:05.2f}')
        self.info.set(f'{video.path.name}  ·  {video.width}×{video.height}  ·  {video.duration:.2f} 秒  ·  {video.subtitle_count} 条字幕轨')
        if plan and plan.method == 'hard':
            self.status.set(f'已读取 {len(self.regions)} 段核对过的画面字幕选区')
        elif plan:
            self.status.set('已读取核对结果：仅删除独立字幕轨')
        else:
            self.status.set('')
        self.view.set(VIEWS[0])
        self.refresh_list()
        self.button_state()
        self.redraw()

    def on_seek(self, value):
        if self.video is None or self.busy:
            return
        if self.seek_token is not None:
            self.window.after_cancel(self.seek_token)
        self.seek_token = self.window.after(130, lambda: self.seek(float(value)))

    def seek(self, value):
        if self.seek_token is not None:
            self.window.after_cancel(self.seek_token)
            self.seek_token = None
        if self.video is None:
            return
        try:
            self.timestamp, self.frame = seek_frame(self.video, value)
            mins, secs = divmod(self.timestamp, 60)
            self.position.set(f'{int(mins):02d}:{secs:05.2f}')
            self.redraw()
        except Exception as exc:
            self.status.set(str(exc))

    def selected(self):
        values = self.listbox.curselection()
        return values[0] if values else None

    def current(self):
        if self.draft is None:
            raise ValueError('请先拖动鼠标框出字幕，或使用识别按钮。')
        region = Region(*self.draft, float(self.begin.get()), float(self.end.get()),
                        MODES[self.mode.get()], int(self.halo.get()), self.clean, self.alternate)
        region.validate(self.video)
        return region

    def active_regions(self):
        rows = self.regions.copy()
        if self.draft:
            try:
                edit = self.current()
            except (ValueError, KeyError):
                return rows
            index = self.selected()
            if index is None:
                rows.append(edit)
            else:
                rows[index] = edit
        return rows

    def redraw(self, _=None):
        if self.frame is None:
            return
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 10 or height < 10:
            return
        mode = self.view.get()
        rows = self.active_regions()
        display = self.frame
        if mode == VIEWS[2] and self.detail_result and self.detail_result[:2] == (self.timestamp, rows):
            display = self.detail_result[2]
        elif mode != VIEWS[0]:
            active = [r for r in rows if r.start <= self.timestamp < r.end]
            if mode == VIEWS[2]:
                try:
                    self.preview_references(active)
                except (OSError, ValueError) as exc:
                    self.status.set(f'干净帧读取失败：{exc}')
            result, mask, _, _ = repair(self.frame, rows, self.timestamp, self.references, mask_preview=True)
            if mode == VIEWS[1]:
                display = self.frame.copy()
                display[mask > 0] = (90, 80, 255)
            else:
                display = result
        fh, fw = display.shape[:2]
        factor = min(width/fw, height/fh)
        dw, dh = round(fw*factor), round(fh*factor)
        x, y = (width-dw)//2, (height-dh)//2
        self.bounds = (x, y, dw, dh)
        image = Image.fromarray(cv2.cvtColor(display, cv2.COLOR_BGR2RGB)).resize((dw, dh), Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(image)
        self.canvas.delete('all')
        self.canvas.create_image(x, y, anchor='nw', image=self.photo)
        if mode != VIEWS[2]:
            for region in self.regions:
                if region.start <= self.timestamp < region.end:
                    self.box((region.x0, region.y0, region.x1, region.y1), '#a8d7ff')
            if self.draft:
                self.box(self.draft, '#44e3bf')

    def box(self, coordinates, color):
        x, y, w, h = self.bounds
        a, b, c, d = coordinates
        self.canvas.create_rectangle(x+a*w, y+b*h, x+c*w, y+d*h, outline=color, width=2)

    def normal(self, event):
        x, y, w, h = self.bounds
        return tuple(max(0, min(1, q)) for q in ((event.x-x)/w, (event.y-y)/h))

    def drag_start(self, event):
        if self.bounds and not self.busy:
            self.anchor = self.normal(event)
            self.view.set(VIEWS[0])

    def drag_move(self, event):
        if self.anchor is not None:
            a, b = self.anchor
            c, d = self.normal(event)
            self.draft = (min(a, c), min(b, d), max(a, c), max(b, d))
            self.canvas.delete('draft')
            x, y, w, h = self.bounds
            l, t, r, b = self.draft
            self.canvas.create_rectangle(x+l*w, y+t*h, x+r*w, y+b*h, outline='#44e3bf', width=2, tags='draft')

    def drag_end(self, event):
        if self.anchor is not None:
            self.drag_move(event)
            self.anchor = None
            self.redraw()

    def set_time(self, variable):
        if self.video:
            variable.set(f'{self.timestamp:.3f}')
            self.redraw()

    def mark_clean(self):
        if self.video and not self.busy:
            self.clean = round(self.timestamp, 6)
            self.alternate = None
            self.references[self.clean] = self.frame.copy()
            self.clean_label.set(f'{self.clean:.2f} 秒')
            self.redraw()

    def clear_clean(self):
        if self.busy:
            return
        self.clean = None
        self.alternate = None
        self.clean_label.set('未选干净帧')
        self.redraw()

    def refresh_list(self, index=None):
        self.listbox.delete(0, 'end')
        for i, r in enumerate(self.regions, 1):
            tag = '字形' if r.mode == 'text' else '整框'
            self.listbox.insert('end', f'{i:02d}  {r.start:.2f}–{r.end:.2f} 秒   {tag}')
        if index is not None:
            self.listbox.selection_set(index)

    def add(self, update=False):
        if not self.video or self.busy:
            return
        try:
            region = self.current()
            i = self.selected() if update else None
            if update and i is None:
                raise ValueError('请先选中要更新的字幕区域。')
            if i is None:
                self.regions.append(region)
            else:
                self.regions[i] = region
            self.draft = None
            self.refresh_list(i)
            self.redraw()
        except ValueError as exc:
            messagebox.showinfo('检查选区', str(exc))

    def select(self, _=None):
        index = self.selected()
        if self.busy or index is None:
            return
        r = self.regions[index]
        self.draft = (r.x0, r.y0, r.x1, r.y1)
        self.begin.set(repr(float(r.start)))
        self.end.set(repr(float(r.end)))
        self.mode.set(next(k for k, v in MODES.items() if v == r.mode))
        self.halo.set(str(r.halo))
        self.clean = r.clean_time
        self.alternate = r.alternate_time
        self.clean_label.set(' / '.join(f'{t:.2f}' for t in r.reference_times()) + ' 秒' if r.reference_times() else '未选干净帧')
        position = (r.start+r.end)/2
        self.slider.set(position)
        self.seek(position)

    def remove(self):
        index = self.selected()
        if not self.busy and index is not None:
            self.regions.pop(index)
            self.draft = None
            self.refresh_list()
            self.redraw()

    def detect(self):
        if self.frame is None or self.busy or self.batch_count:
            return
        frame = self.frame.copy()
        self.begin_work('正在识别当前帧底部字幕')
        self.start_thread(lambda: suggest_regions(frame, self.get_ocr()), 'detected')

    def get_ocr(self):
        if self.ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self.ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        return self.ocr

    def scan(self):
        if self.video is None or self.busy or self.batch_count:
            return
        video, selection = self.video, self.draft
        self.cancel = threading.Event()
        cancel = self.cancel
        self.bar['value'] = 0
        self.begin_work('正在扫描字幕区间')
        self.start_thread(lambda: scan_subtitles(video, scope=selection,
                                                progress=lambda p,s: self.events.put(('progress',(p,s))),
                                                cancel=cancel), 'scanned')

    def detail_preview(self):
        if self.video is None or self.busy or self.batch_count:
            return
        stamp, frame, rows = self.timestamp, self.frame.copy(), self.active_regions()
        if not any(r.start <= stamp < r.end for r in rows):
            self.status.set('请拖到字幕出现的时间，并先选择字幕区域。')
            return
        video = self.video
        needed = {ts for r in rows if r.start <= stamp < r.end for ts in r.reference_times()}
        refs = self.references.copy()
        self.begin_work('正在精修这一帧')
        def work():
            for ts in needed - refs.keys():
                refs[ts] = seek_frame(video, ts)[1]
            device = 'cpu' if self.temporal_ready else self.device
            result, _, _, _ = repair(frame, rows, stamp, refs, detail=DetailInpainting(device=device))
            return stamp, rows, result
        self.start_thread(work, 'detail_previewed')

    def preview_references(self, rows):
        needed = {t for r in rows for t in r.reference_times()}
        for ts in needed - self.references.keys():
            self.references[ts] = seek_frame(self.video, ts)[1]
        while len(self.references) > max(12, len(needed)):
            old = next(key for key in self.references if key not in needed)
            del self.references[old]

    def begin_work(self, status):
        self.busy = True
        self.status.set(status)
        self.button_state()

    def start_thread(self, work, success):
        def run():
            try:
                self.events.put((success, work()))
            except Cancelled:
                self.events.put(('cancelled', None))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def current_plan(self, method):
        if method == 'hard' and self.draft is not None:
            self.current()
        plan = Plan(method, tuple(self.active_regions()) if method == 'hard' else ())
        plan.validate(self.video)
        return plan

    def save_current_plan(self):
        if self.video is None or self.busy or self.batch_count:
            return
        try:
            plan = self.current_plan('hard')
            self.plan_cache.save(self.source, self.video, plan)
            self.status.set(f'已保存 {len(plan.regions)} 段选区，再打开同一原片时会自动读取。')
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法保存选区', str(exc))

    def start_batch(self):
        if self.busy or self.batch_count:
            return
        paths = filedialog.askopenfilenames(filetypes=VIDEO_FILETYPES, title='选择要批量去字幕的视频')
        if not paths:
            return
        home = DEFAULT_OUTPUT if DEFAULT_OUTPUT.parent.is_dir() else Path.home() / 'Videos' / '去字幕输出'
        home.mkdir(parents=True, exist_ok=True)
        folder = filedialog.askdirectory(initialdir=home, title='选择这批视频的输出文件夹')
        if not folder:
            return
        paths = tuple(dict.fromkeys(paths))
        self.batch_count = len(paths)
        self.bar['value'] = 0
        self.cancel = cancel = threading.Event()
        mode = self.detail.get()
        self.batch_status.set(f'批量开始，共 {self.batch_count} 个视频')
        self.begin_work('正在准备第 1 个视频')

        def review(clip, index, release):
            reply = queue.Queue(maxsize=1)
            regions = clip.candidates
            target = (regions[0].start+regions[0].end)/2 if regions else 0
            stamp, frame = seek_frame(clip.video, target)
            self.events.put(('batch_review', (clip, index, reply, stamp, frame)))
            started = time.monotonic()
            release_at = started + 60
            while True:
                check_cancel(cancel)
                if release_at is not None and time.monotonic() >= release_at:
                    release()
                    release_at = None
                try:
                    return reply.get(timeout=.20)
                except queue.Empty:
                    continue

        def progress(stage, index, label, p, text):
            self.events.put(('batch_progress', (stage, index, label, p, text)))

        self.start_thread(lambda: run_batch(paths, folder, self.plan_cache, review, progress, cancel=cancel,
                                            device=self.device, high_detail=mode != DETAIL_MODES[0],
                                            reuse_detail=mode == DETAIL_MODES[1], use_temporal=mode == TEMPORAL_OPTION), 'batch_done')

    def approve(self, method):
        if not self.review_slot or not self.cancel or self.cancel.is_set():
            return
        _, index, reply = self.review_slot
        try:
            plan = self.current_plan(method) if method else None
        except ValueError as exc:
            messagebox.showerror('检查批量选区', str(exc))
            return
        self.review_slot = None
        self.begin_work(f'正在处理第 {index}/{self.batch_count} 个视频')
        reply.put_nowait(plan)

    def export(self, hard):
        if self.video is None or self.busy or self.batch_count:
            return
        try:
            plan = self.current_plan('hard' if hard else 'soft')
            home = DEFAULT_OUTPUT if DEFAULT_OUTPUT.parent.is_dir() else Path.home() / 'Videos' / '去字幕输出'
            home.mkdir(parents=True, exist_ok=True)
            suffix = '.mp4' if hard else self.video.path.suffix
            stem = self.video.path.stem + ('_画面去字幕' if hard else '_无字幕轨')
            name = home / (stem + suffix)
            n = 2
            while name.exists():
                name = home / (f'{stem}_{n}' + suffix)
                n += 1
            path = filedialog.asksaveasfilename(initialdir=home, initialfile=name.name, defaultextension=suffix,
                                                filetypes=[('视频文件', '*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts')])
            if not path:
                return
            video = self.video
            source = self.source
            detail = hard and self.detail.get() != DETAIL_MODES[0]
            temporal = hard and self.detail.get() == TEMPORAL_OPTION
            reuse = self.detail.get() == DETAIL_MODES[1]
            self.bar['value'] = 0
            self.cancel = threading.Event()
            cancel = self.cancel
            self.begin_work('正在导出')
            self.start_thread(lambda: process(video, path, plan.regions, progress=lambda p,s: self.events.put(('progress',(p,s))), cancel=cancel,
                                              high_detail=detail and not temporal, reuse_detail=reuse, detail_device=self.device,
                                              temporal_session=start_temporal(self.device) if temporal else None,
                                              source_guard=source.check), 'exported')
        except (ValueError, OSError) as exc:
            messagebox.showerror('无法导出', str(exc))

    def collect(self):
        while True:
            try:
                event, result = self.events.get_nowait()
            except queue.Empty:
                break
            if event == 'progress':
                self.bar['value'], status = result
                self.status.set(status)
                continue
            if event == 'batch_progress':
                if self.batch_count and self.cancel and not self.cancel.is_set():
                    stage, index, name, value, status = result
                    if stage == 'render':
                        self.bar['value'] = ((index - 1) + value) / self.batch_count
                        self.status.set(f'{index}/{self.batch_count}  {name}  {status}')
                    else:
                        self.batch_status.set(f'预扫 {index}/{self.batch_count}  {name}  {status}')
                continue
            if event == 'batch_review':
                if self.cancel and not self.cancel.is_set():
                    clip, index, reply, stamp, frame = result
                    self.review_slot = clip, index, reply
                    self.busy = False
                    self.show_video(clip.source, clip.video, stamp, frame, candidates=clip.candidates)
                    self.status.set(f'{index}/{self.batch_count}  请核对 {len(clip.candidates)} 段候选选区后批准，或跳过。')
                continue
            self.busy = False
            self.cancel = None
            self.batch_count = 0
            self.review_slot = None
            if self.close_pending:
                self.window.destroy()
                return
            self.button_state()
            if event == 'opened':
                self.show_video(*result)
            elif event == 'batch_done':
                completed, skipped, errors = len(result['completed']), len(result['skipped']), result['errors']
                status = '批量已取消' if result['cancelled'] else '批量完成'
                self.batch_status.set(f'{status}  ·  已导出 {completed}  ·  跳过 {skipped}  ·  失败 {len(errors)}')
                self.status.set('')
                if not result['cancelled']:
                    self.bar['value'] = 1
                if errors:
                    summary = '\n'.join(f'{name}：{error}' for name, error in errors[:8])
                    if len(errors) > 8:
                        summary += f'\n另有 {len(errors)-8} 个失败文件。'
                    messagebox.showwarning('部分视频处理失败', summary)
            elif event == 'detected':
                if result:
                    # Bottom-third OCR is a suggestion only. The user can move or redraw the box.
                    largest = max(result, key=lambda r: (r[2]-r[0])*(r[3]-r[1]))
                    neighbors = [r for r in result if r[1] < largest[3] + .025 and r[3] > largest[1] - .025]
                    self.draft = (min(r[0] for r in neighbors), min(r[1] for r in neighbors),
                                  max(r[2] for r in neighbors), max(r[3] for r in neighbors))
                    self.listbox.selection_clear(0, 'end')
                    self.view.set(VIEWS[0])
                    self.status.set('已标出候选区域，请核对位置和起止时间。')
                    self.redraw()
                else:
                    self.status.set('这一帧未找到字幕。可拖动到字幕出现的位置，或手动画框。')
            elif event == 'scanned':
                self.bar['value'] = 1
                if result:
                    self.draft = None
                    self.regions = list(dict.fromkeys([*self.regions, *result]))
                    self.refresh_list()
                    self.status.set(f'标出 {len(result)} 段候选字幕。请预览并调整起止时间。')
                    self.redraw()
                else:
                    self.status.set('未识别到字幕区间，可手动选框。')
            elif event == 'detail_previewed':
                self.detail_result = result
                if self.detail.get() == DETAIL_MODES[0] and DETAIL_MODES[1] in self.detail_modes:
                    self.detail.set(DETAIL_MODES[1])
                self.view.set(VIEWS[2])
                self.status.set('已显示精修预览。')
                self.redraw()
            elif event == 'error':
                self.status.set('处理未完成')
                messagebox.showerror('处理失败', result)
            elif event == 'cancelled':
                self.bar['value'] = 0
                self.status.set('处理已取消')
            elif event == 'exported':
                output = Path(result['path'])
                self.status.set(f'已导出 {output.name}')
                if messagebox.askyesno('导出完成', f'{output.name}\n\n打开输出文件夹？'):
                    os.startfile(output.parent)
        self.window.after(95, self.collect)

    def cancel_export(self):
        if self.cancel:
            self.cancel.set()
            self.review_slot = None
            self.begin_work('正在取消')

    def close(self):
        if self.cancel:
            if messagebox.askyesno('关闭', '正在处理视频。取消后关闭窗口？'):
                self.close_pending = True
                self.cancel_export()
        else:
            self.window.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    if os.getenv('R52_STTN_UI_TEST')=='1':
        root.withdraw()
        desk=Desk(root)
        root.update_idletasks()
        if not desk.temporal_ready or desk.detail.get()!=TEMPORAL_OPTION:
            raise RuntimeError('STTN 未就绪')
        print('R376_DESKTOP_OK',desk.device,flush=True)
        root.destroy()
    else:
        Desk(root)
        root.mainloop()
