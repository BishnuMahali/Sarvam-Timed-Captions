"""
Copyright (c) 2026 Bishnu Mahali
Licensed under the MIT License. See LICENSE for details.

Sarvam Timed Captions (STC) - v1.2.0
Multi-Engine Indic Transcription Studio (Sarvam AI Saaras v4, Whisper, HuggingFace)
"""

import os
import sys
import shutil
import subprocess
import threading
import queue
import requests
import json
import base64
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
from tkinterdnd2 import TkinterDnD, DND_FILES
from pydub import AudioSegment
from pydub.silence import detect_silence
import pysrt

# Core Config
SARVAM_URL = "https://api.sarvam.ai/speech-to-text"

# Path Logic: Ensure we use the project root even if run from SRC/
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR) if os.path.basename(SCRIPT_DIR).upper() == "SRC" else SCRIPT_DIR

CONFIG_DIR = os.path.join(BASE_DIR, "CONFIG")
TEMP_DIR = os.path.join(BASE_DIR, "TEMP")
CONFIG_FILE = os.path.join(CONFIG_DIR, ".stc_config.json")

# Ensure core directories exist
os.makedirs(CONFIG_DIR, exist_ok=True)
os.makedirs(TEMP_DIR, exist_ok=True)

# Set customtkinter appearance and theme (system-aware by default, refined in STCGui)
ctk.set_appearance_mode("system")
ctk.set_default_color_theme("dark-blue")

def cleanup_temp():
    """Wipes the TEMP directory to keep root clean."""
    if os.path.exists(TEMP_DIR):
        for f in os.listdir(TEMP_DIR):
            try:
                path = os.path.join(TEMP_DIR, f)
                if os.path.isfile(path): os.remove(path)
                elif os.path.isdir(path): shutil.rmtree(path)
            except: pass

# Sarvam AI Supported Models & Modes
SARVAM_MODELS = ["saaras:v4", "saaras:v3"]
DEFAULT_SARVAM_MODEL = "saaras:v4"

SARVAM_MODES = {
    "Code-Mixed (Hindi + English Words)": "codemix",
    "Standard Script": "transcribe",
    "Romanized (Latin Script)": "translit",
    "Verbatim (With Fillers)": "verbatim",
    "English Translation": "translate",
}
DEFAULT_SARVAM_MODE = "Code-Mixed (Hindi + English Words)"

LANG_MAP = {
    "Bengali": "bn-IN",
    "Hindi": "hi-IN",
    "English": "en-IN",
    "Tamil": "ta-IN",
    "Telugu": "te-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
    "Marathi": "mr-IN",
    "Gujarati": "gu-IN",
    "Punjabi": "pa-IN",
    "Odia": "or-IN",
    "Assamese": "as-IN",
    "Maithili": "mai-IN",
    "Sanskrit": "sa-IN",
    "Urdu": "ur-IN",
    "Nepali": "ne-IN",
    "Sindhi": "sd-IN",
    "Konkani": "kok-IN",
    "Dogri": "doi-IN",
    "Kashmiri": "ks-IN",
    "Bodo": "brx-IN",
    "Santali": "sat-IN",
    "Manipuri": "mni-IN",
}

def build_sarvam_payload(model="saaras:v4", mode="codemix", language_code="hi-IN", with_timestamps="true"):
    """
    Constructs the data payload for Sarvam AI speech-to-text request.
    Handles user-friendly display labels or raw API mode names.
    """
    api_mode = SARVAM_MODES.get(mode, mode) if mode in SARVAM_MODES else mode
    if api_mode not in SARVAM_MODES.values():
        api_mode = "codemix"
    
    api_model = model if model in SARVAM_MODELS else DEFAULT_SARVAM_MODEL
    
    return {
        "model": api_model,
        "mode": api_mode,
        "language_code": language_code,
        "with_timestamps": str(with_timestamps).lower()
    }

def parse_sarvam_response(data, chunk_duration_sec=0.0):
    """
    Parses Sarvam AI STT response data into a list of segment dicts:
    [{'text': str, 'start_time_seconds': float, 'end_time_seconds': float}, ...]
    Handles:
      1. REST API format with 'timestamps' dict containing 'words', 'start_time_seconds', 'end_time_seconds'
      2. Segments list format (legacy/batch)
      3. Fallback to 'transcript' spanning chunk_duration_sec
    """
    segments = []
    if not isinstance(data, dict):
        return segments
        
    # 1. Check for timestamps object with words and start/end time arrays (Sarvam REST API)
    if "timestamps" in data and isinstance(data["timestamps"], dict):
        ts = data["timestamps"]
        words = ts.get("words", [])
        starts = ts.get("start_time_seconds", [])
        ends = ts.get("end_time_seconds", [])
        if words and len(words) == len(starts) == len(ends):
            segments = [
                {"text": str(w).strip(), "start_time_seconds": float(s), "end_time_seconds": float(e)}
                for w, s, e in zip(words, starts, ends)
                if str(w).strip()
            ]
            
    # 2. Check for legacy/batch segments list
    if not segments and "segments" in data and isinstance(data["segments"], list) and data["segments"]:
        segments = data["segments"]
        
    # 3. Fallback to full transcript if segment-level timestamps are not present
    if not segments and "transcript" in data:
        full_text = str(data.get("transcript", "")).strip()
        if full_text:
            segments = [{"text": full_text, "start_time_seconds": 0.0, "end_time_seconds": float(chunk_duration_sec)}]
            
    return segments

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large", "turbo"]

def detect_hardware_acceleration():
    info = {"recommended": "cpu", "cuda_available": False, "devices": []}
    try:
        import torch
        if torch.cuda.is_available():
            info["cuda_available"] = True
            info["recommended"] = "cuda"
            for i in range(torch.cuda.device_count()):
                info["devices"].append(torch.cuda.get_device_name(i))
    except: pass
    return info

def extract_audio(video_path, audio_path):
    command = ["ffmpeg", "-y", "-i", video_path, "-map", "0:a:0", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", audio_path]
    try:
        kwargs = {"capture_output": True, "text": True}
        if os.name == 'nt':
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.run(command, **kwargs)
        return True
    except Exception:
        return False

def check_whisper_model_cached(model_name):
    try:
        cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "whisper")
        if not os.path.exists(cache_dir):
            return False
        for f in os.listdir(cache_dir):
            if f.startswith(model_name) and f.endswith(".pt"):
                return True
    except:
        pass
    return False

def split_audio_fixed(audio, target_len_ms):
    MIN_CHUNK_MS = 100  # Minimum chunk length to avoid API rejection (Sarvam requires >= ~13ms)
    total_len = len(audio)
    chunks = []
    for i in range(0, total_len, target_len_ms):
        p_start = i
        p_end = min(total_len, i + target_len_ms)
        chunks.append({
            "audio": audio[p_start:p_end],
            "start_sec": p_start / 1000.0,
            "duration_sec": (p_end - p_start) / 1000.0
        })
    # Merge tiny tail chunk into the previous one
    if len(chunks) > 1 and chunks[-1]["duration_sec"] * 1000 < MIN_CHUNK_MS:
        tail = chunks.pop()
        chunks[-1]["audio"] = chunks[-1]["audio"] + tail["audio"]
        chunks[-1]["duration_sec"] += tail["duration_sec"]
    return chunks

def split_audio_smart(audio, target_len_ms, min_silence_len=200, silence_thresh=-40):
    total_len = len(audio)
    cut_points = [0]
    current_start = 0
    
    # We search for silence in a window around the target cut point
    # Search window: from target - 1500ms to target + 1500ms
    window_half = 1500
    
    while current_start + target_len_ms < total_len:
        target_cut = current_start + target_len_ms
        
        # Ensure we don't make a segment shorter than 1000ms
        search_start = max(current_start + 1000, target_cut - window_half)
        search_end = min(total_len - 1000, target_cut + window_half)
        
        cut_point = target_cut
        
        if search_start < search_end:
            search_segment = audio[search_start:search_end]
            silences = detect_silence(search_segment, min_silence_len=min_silence_len, silence_thresh=silence_thresh)
            
            if not silences:
                # Try higher threshold (softer background noise / louder parts)
                silences = detect_silence(search_segment, min_silence_len=min_silence_len, silence_thresh=silence_thresh + 8)
                
            if silences:
                # Find the silence interval closest to the target cut relative point
                target_rel = target_cut - search_start
                closest_mid = None
                min_diff = float('inf')
                
                for start_rel, end_rel in silences:
                    mid_rel = (start_rel + end_rel) / 2
                    diff = abs(mid_rel - target_rel)
                    if diff < min_diff:
                        min_diff = diff
                        closest_mid = search_start + mid_rel
                
                if closest_mid is not None:
                    cut_point = int(closest_mid)
                    
        cut_points.append(cut_point)
        current_start = cut_point
        
    cut_points.append(total_len)
    
    # Generate chunk dicts
    MIN_CHUNK_MS = 100  # Minimum chunk length to avoid API rejection
    chunks = []
    for i in range(len(cut_points) - 1):
        p_start = cut_points[i]
        p_end = cut_points[i+1]
        chunks.append({
            "audio": audio[p_start:p_end],
            "start_sec": p_start / 1000.0,
            "duration_sec": (p_end - p_start) / 1000.0
        })
    # Merge tiny tail chunk into the previous one
    if len(chunks) > 1 and chunks[-1]["duration_sec"] * 1000 < MIN_CHUNK_MS:
        tail = chunks.pop()
        chunks[-1]["audio"] = chunks[-1]["audio"] + tail["audio"]
        chunks[-1]["duration_sec"] += tail["duration_sec"]
    return chunks

def subdivide_segments(segments, max_duration_sec):
    subdivided = []
    for s in segments:
        text = s.get("text", "").strip()
        start = s.get("start_time_seconds", 0.0)
        end = s.get("end_time_seconds", 0.0)
        duration = end - start
        
        if not text:
            continue
            
        if duration <= max_duration_sec:
            subdivided.append(s)
            continue
            
        words = text.split()
        if not words:
            continue
            
        time_per_word = duration / len(words)
        
        current_words = []
        current_start = start
        
        for i, word in enumerate(words):
            current_words.append(word)
            expected_duration = len(current_words) * time_per_word
            
            if expected_duration >= max_duration_sec or i == len(words) - 1:
                current_end = current_start + expected_duration
                if i == len(words) - 1:
                    current_end = end
                
                subdivided.append({
                    "text": " ".join(current_words),
                    "start_time_seconds": current_start,
                    "end_time_seconds": current_end
                })
                current_start = current_end
                current_words = []
                
    return subdivided

class TaskCancelledError(Exception):
    """Raised when the user requests task cancellation."""


# Cohesive Studio Palette (Light, Dark) tuples for system-aware rendering
# Light mode uses soft cool-slate greys instead of stark white to avoid glare & low contrast.
THEME = {
    "bg_app": ("#d4dbe4", "#0b1120"),
    "bg_card": ("#e8edf3", "#151f32"),
    "bg_sub": ("#dce3ec", "#101829"),
    "bg_input": ("#f2f5f9", "#0f172a"),
    "bg_term": ("#dde3ec", "#080d18"),
    "border": ("#aebac9", "#26334a"),
    "border_strong": ("#7d8fa6", "#384967"),
    "text": ("#0f172a", "#f1f5f9"),
    "text_muted": ("#334155", "#94a3b8"),
    "text_disabled": ("#64748b", "#64748b"),
    "accent": ("#4338ca", "#6366f1"),
    "accent_hover": ("#3730a3", "#4f46e5"),
    "cyan": ("#0369a1", "#38bdf8"),
    "emerald": ("#047857", "#10b981"),
    "amber": ("#b45309", "#f59e0b"),
    "rose": ("#be123c", "#f43f5e"),
    "rose_hover": ("#9f1239", "#e11d48"),
    "btn_neutral": ("#cfd8e3", "#223047"),
    "btn_neutral_hover": ("#bdc8d7", "#2f415e"),
    "dropdown_btn": ("#cfd8e3", "#1e293b"),
    "dropdown_hover": ("#bdc8d7", "#2b3b55"),
    "drop_bg": ("#dde5f0", "#111a2e"),
    "drop_hover": ("#d0dbeb", "#17233d"),
    "seg_track": ("#c7d1de", "#0f172a"),
    "seg_selected": ("#f8fafc", "#6366f1"),
    "seg_selected_hover": ("#ffffff", "#4f46e5"),
    "seg_text": ("#0f172a", "#f8fafc"),
    "pill_bg": ("#d4dce7", "#0f172a"),
    "switch_track": ("#94a3b8", "#334155"),
    "switch_thumb": ("#ffffff", "#f1f5f9"),
}

ENGINE_LABELS = {
    "Sarvam Cloud": "Sarvam AI (Cloud)",
    "Whisper Local": "Whisper (Local)",
    "HuggingFace": "HuggingFace (Local)",
}
ENGINE_TO_TAB = {v: k for k, v in ENGINE_LABELS.items()}


def probe_media_duration(file_path):
    """Return formatted duration string (MM:SS or HH:MM:SS) via ffprobe if available."""
    if not shutil.which("ffprobe") or not os.path.isfile(file_path):
        return None
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            file_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        if res.returncode == 0 and res.stdout.strip():
            total_sec = int(float(res.stdout.strip()))
            hrs, rem = divmod(total_sec, 3600)
            mins, secs = divmod(rem, 60)
            return f"{hrs}:{mins:02d}:{secs:02d}" if hrs > 0 else f"{mins:02d}:{secs:02d}"
    except Exception:
        pass
    return None


class STCGui(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self):
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)

        self.title("Sarvam Timed Captions — Studio")
        self.geometry("1120x740")
        self.minsize(880, 620)
        self.configure(fg_color=THEME["bg_app"])

        self.log_queue = queue.Queue()
        self.srt_queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.is_running = False
        self.last_output_srt = None
        self.key_visible = False
        self.adv_expanded = True
        self.auto_scroll_var = tk.BooleanVar(value=True)
        self.appearance_var = tk.StringVar(value="System")
        self.console_tab = "logs"
        self.srt_count = 0

        # 1. Initialize ALL persisted variables first
        self.engine_var = tk.StringVar(value="Sarvam AI (Cloud)")
        self.lang_var = tk.StringVar(value="Bengali")
        self.model_var = tk.StringVar(value="medium")
        self.hf_model_var = tk.StringVar(value="ai4bharat/indicwhisper-large")
        self.key_var = tk.StringVar()
        self.path_var = tk.StringVar()

        self.sarvam_model_var = tk.StringVar(value=DEFAULT_SARVAM_MODEL)
        self.sarvam_mode_var = tk.StringVar(value=DEFAULT_SARVAM_MODE)
        self.sarvam_plan_var = tk.StringVar(value="Starter (60 RPM)")
        self.sarvam_custom_rpm_var = tk.StringVar(value="60")
        self.chunk_len_var = tk.StringVar(value="2")
        self.chunking_mode_var = tk.StringVar(value="throttle")
        self.enable_chunking_var = tk.BooleanVar(value=True)
        self.smart_silence_var = tk.BooleanVar(value=True)
        self.file_info_var = tk.StringVar(value="No media file selected")

        # 2. Load saved settings before building UI so theme & state align immediately
        self.load_settings()
        ctk.set_appearance_mode(self.appearance_var.get().lower())

        self.build_ui()

        # 3. Sync UI panels to loaded settings
        self.sync_engine_segmented()
        self.toggle_engine_ui()
        self.update_key_badge()
        self.update_chunk_summary_pill()
        self.set_pipeline_state("idle")

        # 4. Bind auto-save and reactive UI updates
        self.engine_var.trace_add("write", lambda *args: self.handle_engine_change())
        self.enable_chunking_var.trace_add("write", lambda *args: self.update_chunking_controls_visibility())
        self.sarvam_plan_var.trace_add("write", lambda *args: self.update_custom_rpm_visibility())
        self.model_var.trace_add("write", lambda *args: self.update_whisper_status_label())
        self.key_var.trace_add("write", lambda *args: self.update_key_badge())
        self.chunk_len_var.trace_add("write", lambda *args: self.update_chunk_summary_pill())
        self.smart_silence_var.trace_add("write", lambda *args: self.update_chunk_summary_pill())

        for var in [
            self.engine_var, self.lang_var, self.model_var, self.hf_model_var,
            self.key_var, self.sarvam_model_var, self.sarvam_mode_var,
            self.sarvam_plan_var, self.sarvam_custom_rpm_var, self.chunk_len_var,
            self.chunking_mode_var, self.enable_chunking_var, self.smart_silence_var,
            self.appearance_var,
        ]:
            var.trace_add("write", lambda *args: self.save_settings())

        # Register Drag and Drop for the whole window
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", self.on_file_drop)

        # Ensure clicking X (cross icon) cleanly exits GUI + background terminal
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.after(100, self.process_logs)

    # ---------- UI Styling Helpers ----------
    def _card(self, parent, **kwargs):
        opts = {
            "corner_radius": 12,
            "border_width": 1,
            "border_color": THEME["border"],
            "fg_color": THEME["bg_card"],
        }
        opts.update(kwargs)
        return ctk.CTkFrame(parent, **opts)

    def _option_menu(self, parent, variable, values, height=32, command=None):
        return ctk.CTkOptionMenu(
            parent,
            variable=variable,
            values=values,
            height=height,
            corner_radius=8,
            fg_color=THEME["bg_input"],
            button_color=THEME["dropdown_btn"],
            button_hover_color=THEME["dropdown_hover"],
            text_color=THEME["text"],
            dropdown_fg_color=THEME["bg_card"],
            dropdown_hover_color=THEME["btn_neutral"],
            dropdown_text_color=THEME["text"],
            font=("Segoe UI", 12),
            command=command,
        )

    def _entry(self, parent, textvariable, height=32, show=None, placeholder="", width=None):
        opts = {
            "textvariable": textvariable,
            "height": height,
            "corner_radius": 8,
            "border_width": 1,
            "border_color": THEME["border"],
            "fg_color": THEME["bg_input"],
            "text_color": THEME["text"],
            "font": ("Segoe UI", 12),
        }
        if show is not None:
            opts["show"] = show
        if placeholder:
            opts["placeholder_text"] = placeholder
        if width is not None:
            opts["width"] = width
        return ctk.CTkEntry(parent, **opts)

    def _section_header(self, parent, title, right_widget_factory=None):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            row,
            text=title,
            font=("Segoe UI", 11, "bold"),
            text_color=THEME["cyan"],
        ).pack(side="left")
        if right_widget_factory:
            right_widget_factory(row)
        return row

    def _form_row(self, parent, label_text, width=96):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(
            row,
            text=label_text,
            width=width,
            anchor="w",
            font=("Segoe UI", 12),
            text_color=THEME["text_muted"],
        ).pack(side="left")
        return row

    def _segmented_button(self, parent, values, command, height=32, font_size=12):
        return ctk.CTkSegmentedButton(
            parent,
            values=values,
            command=command,
            height=height,
            corner_radius=8,
            fg_color=THEME["seg_track"],
            selected_color=THEME["seg_selected"],
            selected_hover_color=THEME["seg_selected_hover"],
            unselected_color=THEME["seg_track"],
            unselected_hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["seg_text"],
            font=("Segoe UI", font_size, "bold"),
        )

    def _bind_dropzone_events(self, widget):
        widget.drop_target_register(DND_FILES)
        widget.dnd_bind("<<Drop>>", self.on_file_drop)
        widget.bind("<Button-1>", lambda _e: self.browse_file())

    # ---------- Build UI ----------
    def build_ui(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=18, pady=14)

        # Header Bar
        header = ctk.CTkFrame(container, fg_color="transparent")
        header.pack(fill="x", pady=(0, 12))

        title_block = ctk.CTkFrame(header, fg_color="transparent")
        title_block.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_block,
            text="Sarvam Timed Captions",
            font=("Segoe UI", 21, "bold"),
            text_color=THEME["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_block,
            text="Multi-Engine Indic Transcription Studio  •  Sarvam AI, Whisper & HuggingFace",
            font=("Segoe UI", 11),
            text_color=THEME["text_muted"],
        ).pack(anchor="w", pady=(1, 0))

        # Status Chips + Theme Switcher on Right
        header_right = ctk.CTkFrame(header, fg_color="transparent")
        header_right.pack(side="right", anchor="e")

        ffmpeg_ok = bool(shutil.which("ffmpeg"))
        self._status_chip(
            header_right,
            "FFmpeg Ready" if ffmpeg_ok else "FFmpeg Missing",
            THEME["emerald"] if ffmpeg_ok else THEME["rose"],
        ).pack(side="left", padx=(0, 8))

        hw = detect_hardware_acceleration()
        hw_label = f"CUDA: {hw['devices'][0]}" if (hw["cuda_available"] and hw["devices"]) else "CPU Mode"
        if len(hw_label) > 34:
            hw_label = hw_label[:31] + "..."
        self._status_chip(
            header_right,
            hw_label,
            THEME["cyan"] if hw["cuda_available"] else THEME["text_muted"],
        ).pack(side="left", padx=(0, 10))

        self.theme_seg = self._segmented_button(
            header_right,
            values=["System", "Dark", "Light"],
            command=self.on_theme_change,
            height=28,
            font_size=11,
        )
        self.theme_seg.set(self.appearance_var.get())
        self.theme_seg.pack(side="left")

        # Main Balanced Two-Column Studio Grid (42% Left Sidebar / 58% Right Workspace)
        grid_frame = ctk.CTkFrame(container, fg_color="transparent")
        grid_frame.pack(fill="both", expand=True)
        grid_frame.columnconfigure(0, weight=42, minsize=390)
        grid_frame.columnconfigure(1, weight=58, minsize=440)
        grid_frame.rowconfigure(0, weight=1)

        # LEFT SIDEBAR (Scrollable so small screens / high DPI never clip controls)
        self.left_col = ctk.CTkScrollableFrame(
            grid_frame,
            fg_color="transparent",
            scrollbar_button_color=THEME["switch_track"],
            scrollbar_button_hover_color=THEME["border_strong"],
        )
        self.left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        # RIGHT WORKSPACE (Flex container so Terminal fills all remaining space)
        right_col = ctk.CTkFrame(grid_frame, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_col.columnconfigure(0, weight=1)
        right_col.rowconfigure(0, weight=0)
        right_col.rowconfigure(1, weight=1)

        # ---------- CARD 1: UNIFIED MEDIA SOURCE ----------
        media_card = self._card(self.left_col)
        media_card.pack(fill="x", pady=(0, 12))

        def _media_header_actions(row):
            self.btn_clear_media = ctk.CTkButton(
                row,
                text="Clear",
                width=54,
                height=24,
                corner_radius=6,
                fg_color="transparent",
                hover_color=THEME["btn_neutral"],
                text_color=THEME["text_muted"],
                font=("Segoe UI", 11),
                command=self.clear_media,
            )

        self._section_header(media_card, "MEDIA SOURCE", _media_header_actions)

        self.drop_zone = ctk.CTkFrame(
            media_card,
            corner_radius=10,
            border_width=1,
            border_color=THEME["border_strong"],
            fg_color=THEME["drop_bg"],
        )
        self.drop_zone.pack(fill="x", padx=14, pady=(0, 14))
        self._bind_dropzone_events(self.drop_zone)

        # Empty Dropzone State
        self.media_empty_frame = ctk.CTkFrame(self.drop_zone, fg_color="transparent")
        self.media_empty_frame.pack(fill="x", padx=14, pady=16)
        self._bind_dropzone_events(self.media_empty_frame)

        lbl_drop_title = ctk.CTkLabel(
            self.media_empty_frame,
            text="Drop video or audio here, or click to browse",
            font=("Segoe UI", 12, "bold"),
            text_color=THEME["text"],
        )
        lbl_drop_title.pack()
        self._bind_dropzone_events(lbl_drop_title)

        lbl_drop_sub = ctk.CTkLabel(
            self.media_empty_frame,
            text="MP4  •  MKV  •  MOV  •  AVI  •  MP3  •  WAV  •  M4A  •  FLAC",
            font=("Segoe UI", 10),
            text_color=THEME["text_muted"],
        )
        lbl_drop_sub.pack(pady=(3, 0))
        self._bind_dropzone_events(lbl_drop_sub)

        # Loaded Media State (hidden initially)
        self.media_loaded_frame = ctk.CTkFrame(self.drop_zone, fg_color="transparent")
        self.media_ext_badge = ctk.CTkLabel(
            self.media_loaded_frame,
            text="MP4",
            width=46,
            height=42,
            corner_radius=8,
            fg_color=THEME["accent"],
            text_color="#ffffff",
            font=("Segoe UI", 11, "bold"),
        )
        self.media_ext_badge.pack(side="left", padx=(10, 10), pady=10)

        meta_col = ctk.CTkFrame(self.media_loaded_frame, fg_color="transparent")
        meta_col.pack(side="left", fill="x", expand=True, pady=8)
        self.media_name_label = ctk.CTkLabel(
            meta_col,
            text="",
            anchor="w",
            font=("Segoe UI", 12, "bold"),
            text_color=THEME["text"],
        )
        self.media_name_label.pack(fill="x")
        self.media_meta_label = ctk.CTkLabel(
            meta_col,
            textvariable=self.file_info_var,
            anchor="w",
            font=("Segoe UI", 11),
            text_color=THEME["text_muted"],
        )
        self.media_meta_label.pack(fill="x")

        self.btn_browse = ctk.CTkButton(
            self.media_loaded_frame,
            text="Change",
            width=70,
            height=30,
            corner_radius=8,
            fg_color=THEME["btn_neutral"],
            hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["text"],
            font=("Segoe UI", 11, "bold"),
            command=self.browse_file,
        )
        self.btn_browse.pack(side="right", padx=(8, 10))

        # ---------- CARD 2: ENGINE & LANGUAGE ----------
        engine_card = self._card(self.left_col)
        engine_card.pack(fill="x", pady=(0, 12))

        def _engine_badge(row):
            self.lbl_engine_mode_badge = ctk.CTkLabel(
                row,
                text="Cloud API",
                font=("Segoe UI", 10, "bold"),
                text_color=THEME["text_muted"],
            )
            self.lbl_engine_mode_badge.pack(side="right")

        self._section_header(engine_card, "ENGINE & LANGUAGE", _engine_badge)

        self.engine_seg = self._segmented_button(
            engine_card,
            values=list(ENGINE_LABELS.keys()),
            command=self.on_engine_seg_click,
            height=34,
            font_size=12,
        )
        self.engine_seg.pack(fill="x", padx=14, pady=(0, 10))

        lang_wrap = ctk.CTkFrame(engine_card, fg_color="transparent")
        lang_wrap.pack(fill="x", padx=14)
        row_lang = self._form_row(lang_wrap, "Language:")
        self.lang_combo = self._option_menu(row_lang, self.lang_var, list(LANG_MAP.keys()))
        self.lang_combo.pack(side="left", fill="x", expand=True)

        self.dynamic_frame = ctk.CTkFrame(engine_card, fg_color="transparent")
        self.dynamic_frame.pack(fill="x", padx=14, pady=(6, 14))

        # ---------- CARD 3: COLLAPSIBLE CHUNKING & SILENCE VAD ----------
        chunk_card = self._card(self.left_col)
        chunk_card.pack(fill="x", pady=(0, 4))

        chunk_hdr = ctk.CTkFrame(chunk_card, fg_color="transparent")
        chunk_hdr.pack(fill="x", padx=14, pady=(12, 8))
        ctk.CTkLabel(
            chunk_hdr,
            text="CHUNKING & SILENCE VAD",
            font=("Segoe UI", 11, "bold"),
            text_color=THEME["cyan"],
        ).pack(side="left")

        self.btn_toggle_adv = ctk.CTkButton(
            chunk_hdr,
            text="Hide ▾",
            width=58,
            height=24,
            corner_radius=6,
            fg_color="transparent",
            hover_color=THEME["btn_neutral"],
            text_color=THEME["text_muted"],
            font=("Segoe UI", 11),
            command=self.toggle_advanced_panel,
        )
        self.btn_toggle_adv.pack(side="right")

        self.chunk_summary_pill = ctk.CTkLabel(
            chunk_hdr,
            text="2s • Silence Cut",
            corner_radius=6,
            fg_color=THEME["pill_bg"],
            text_color=THEME["text_muted"],
            font=("Segoe UI", 10, "bold"),
            padx=8,
            pady=2,
        )
        self.chunk_summary_pill.pack(side="right", padx=(0, 6))

        self.adv_body = ctk.CTkFrame(chunk_card, fg_color="transparent")
        self.adv_body.pack(fill="x", padx=14, pady=(0, 14))

        self.chk_chunk = ctk.CTkSwitch(
            self.adv_body,
            text="Enable Audio Chunking & Slicing",
            variable=self.enable_chunking_var,
            fg_color=THEME["switch_track"],
            progress_color=THEME["accent"],
            button_color=THEME["switch_thumb"],
            button_hover_color=THEME["switch_thumb"],
            font=("Segoe UI", 12),
            text_color=THEME["text"],
        )
        self.chk_chunk.pack(anchor="w", pady=(2, 8))

        self.chunking_settings_frame = ctk.CTkFrame(self.adv_body, fg_color="transparent")

        row_len = ctk.CTkFrame(self.chunking_settings_frame, fg_color="transparent")
        row_len.pack(fill="x", pady=4)
        ctk.CTkLabel(
            row_len,
            text="Max Caption Length (sec):",
            anchor="w",
            font=("Segoe UI", 12),
            text_color=THEME["text_muted"],
        ).pack(side="left")
        self.entry_len = self._entry(row_len, self.chunk_len_var, height=30, width=72)
        self.entry_len.pack(side="right")

        self.chk_silence = ctk.CTkSwitch(
            self.chunking_settings_frame,
            text="Align cuts with nearest silence (VAD)",
            variable=self.smart_silence_var,
            fg_color=THEME["switch_track"],
            progress_color=THEME["accent"],
            button_color=THEME["switch_thumb"],
            button_hover_color=THEME["switch_thumb"],
            font=("Segoe UI", 12),
            text_color=THEME["text"],
        )
        self.chk_silence.pack(anchor="w", pady=(6, 8))

        self.sarvam_rate_frame = ctk.CTkFrame(self.chunking_settings_frame, fg_color="transparent")
        self.radio_smart = ctk.CTkRadioButton(
            self.sarvam_rate_frame,
            text="Smart adjust chunk length (No Waiting)",
            variable=self.chunking_mode_var,
            value="smart",
            border_color=THEME["border_strong"],
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            font=("Segoe UI", 12),
            text_color=THEME["text"],
        )
        self.radio_smart.pack(anchor="w", pady=3)
        self.radio_throttle = ctk.CTkRadioButton(
            self.sarvam_rate_frame,
            text="Maintain fixed length and wait/throttle",
            variable=self.chunking_mode_var,
            value="throttle",
            border_color=THEME["border_strong"],
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            font=("Segoe UI", 12),
            text_color=THEME["text"],
        )
        self.radio_throttle.pack(anchor="w", pady=3)

        self.update_chunking_controls_visibility()

        # ---------- RIGHT TOP CARD: CONTROL & PROGRESS ----------
        control_card = self._card(right_col)
        control_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))

        ctrl_top = ctk.CTkFrame(control_card, fg_color="transparent")
        ctrl_top.pack(fill="x", padx=16, pady=(14, 8))

        ctk.CTkLabel(
            ctrl_top,
            text="CONTROL & PROGRESS",
            font=("Segoe UI", 11, "bold"),
            text_color=THEME["cyan"],
        ).pack(side="left")

        self.status_label = ctk.CTkLabel(
            ctrl_top,
            text="READY",
            corner_radius=6,
            fg_color=THEME["pill_bg"],
            text_color=THEME["emerald"],
            font=("Segoe UI", 11, "bold"),
            padx=10,
            pady=3,
        )
        self.status_label.pack(side="left", padx=(10, 0))

        self.progress_meta_label = ctk.CTkLabel(
            ctrl_top,
            text="Select a media file to begin",
            font=("Segoe UI", 11),
            text_color=THEME["text_muted"],
        )
        self.progress_meta_label.pack(side="right")

        # Always-visible Progress Bar + Pipeline Stage Labels
        self.progress = ctk.CTkProgressBar(
            control_card,
            height=10,
            corner_radius=5,
            border_width=1,
            border_color=THEME["border"],
            fg_color=THEME["pill_bg"],
            progress_color=THEME["accent"],
        )
        self.progress.pack(fill="x", padx=16, pady=(4, 6))
        self.progress.set(0.0)

        steps_row = ctk.CTkFrame(control_card, fg_color="transparent")
        steps_row.pack(fill="x", padx=16, pady=(0, 10))
        self.step_labels = {}
        for idx, (key, title) in enumerate([
            ("extract", "Extract Audio"),
            ("chunk", "Silence Split"),
            ("transcribe", "Transcribe"),
            ("export", "Export .SRT"),
        ]):
            lbl = ctk.CTkLabel(
                steps_row,
                text=f"○ {title}",
                font=("Segoe UI", 11),
                text_color=THEME["text_muted"],
            )
            lbl.pack(side="left", expand=True, anchor="w" if idx == 0 else ("e" if idx == 3 else "center"))
            self.step_labels[key] = (lbl, title)

        # Primary + Output Action Buttons
        actions_row = ctk.CTkFrame(control_card, fg_color="transparent")
        actions_row.pack(fill="x", padx=16, pady=(2, 14))

        self.start_btn = ctk.CTkButton(
            actions_row,
            text="START TRANSCRIPTION",
            font=("Segoe UI", 13, "bold"),
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            text_color="#ffffff",
            text_color_disabled=THEME["text_disabled"],
            height=40,
            corner_radius=10,
            command=self.on_primary_action,
        )
        self.start_btn.pack(side="left", fill="x", expand=True)

        self.btn_open_srt = ctk.CTkButton(
            actions_row,
            text="Open .srt",
            width=96,
            height=40,
            corner_radius=10,
            fg_color=THEME["btn_neutral"],
            hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["text"],
            text_color_disabled=THEME["text_disabled"],
            font=("Segoe UI", 12, "bold"),
            state="disabled",
            command=self.open_output_srt,
        )
        self.btn_open_srt.pack(side="left", padx=(8, 0))

        self.btn_open_folder = ctk.CTkButton(
            actions_row,
            text="Open Folder",
            width=104,
            height=40,
            corner_radius=10,
            fg_color=THEME["btn_neutral"],
            hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["text"],
            font=("Segoe UI", 12),
            command=self.open_output_folder,
        )
        self.btn_open_folder.pack(side="left", padx=(8, 0))

        # ---------- RIGHT BOTTOM CARD (EXPANDED): ACTIVITY & TERMINAL ----------
        logs_card = self._card(right_col)
        logs_card.grid(row=1, column=0, sticky="nsew")
        logs_card.columnconfigure(0, weight=1)
        logs_card.rowconfigure(1, weight=1)

        logs_toolbar = ctk.CTkFrame(logs_card, fg_color="transparent")
        logs_toolbar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))

        self.console_seg = self._segmented_button(
            logs_toolbar,
            values=["System Logs", "SRT Preview (0)"],
            command=self.on_console_tab_change,
            height=28,
            font_size=11,
        )
        self.console_seg.set("System Logs")
        self.console_seg.pack(side="left")

        self.btn_clear_logs = ctk.CTkButton(
            logs_toolbar,
            text="Clear",
            width=58,
            height=28,
            corner_radius=8,
            fg_color=THEME["btn_neutral"],
            hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["text"],
            font=("Segoe UI", 11),
            command=self.clear_console,
        )
        self.btn_clear_logs.pack(side="right")

        self.btn_copy_logs = ctk.CTkButton(
            logs_toolbar,
            text="Copy",
            width=58,
            height=28,
            corner_radius=8,
            fg_color=THEME["btn_neutral"],
            hover_color=THEME["btn_neutral_hover"],
            text_color=THEME["text"],
            font=("Segoe UI", 11),
            command=self.copy_console,
        )
        self.btn_copy_logs.pack(side="right", padx=(0, 6))

        self.chk_autoscroll = ctk.CTkCheckBox(
            logs_toolbar,
            text="Auto-scroll",
            variable=self.auto_scroll_var,
            width=20,
            checkbox_width=18,
            checkbox_height=18,
            border_color=THEME["border_strong"],
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            checkmark_color="#ffffff",
            font=("Segoe UI", 11),
            text_color=THEME["text_muted"],
        )
        self.chk_autoscroll.pack(side="right", padx=(0, 10))

        # Terminal & SRT Textboxes stacked in row=1 (fills entire remaining height)
        self.log_text = ctk.CTkTextbox(
            logs_card,
            font=("Consolas", 11.5),
            fg_color=THEME["bg_term"],
            text_color=THEME["text"],
            border_width=1,
            border_color=THEME["border"],
            corner_radius=8,
            wrap="word",
        )
        self.log_text.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))

        self.srt_text = ctk.CTkTextbox(
            logs_card,
            font=("Consolas", 11.5),
            fg_color=THEME["bg_term"],
            text_color=THEME["text"],
            border_width=1,
            border_color=THEME["border"],
            corner_radius=8,
            wrap="word",
        )
        self._apply_console_theme()

        self.write_log("Studio ready. Drop a video or audio file to begin.", level="INFO")

    def _apply_console_theme(self):
        """Sync terminal & SRT tag colors with the active Light/Dark appearance."""
        is_dark = ctk.get_appearance_mode().lower() == "dark"
        if is_dark:
            self.log_text.tag_config("ts", foreground="#64748b")
            self.log_text.tag_config("INFO", foreground="#38bdf8")
            self.log_text.tag_config("OK", foreground="#10b981")
            self.log_text.tag_config("WARN", foreground="#f59e0b")
            self.log_text.tag_config("ERROR", foreground="#f43f5e")
            self.log_text.tag_config("body", foreground="#e2e8f0")
            self.srt_text.tag_config("idx", foreground="#38bdf8")
            self.srt_text.tag_config("time", foreground="#94a3b8")
            self.srt_text.tag_config("cap", foreground="#f8fafc")
        else:
            self.log_text.tag_config("ts", foreground="#475569")
            self.log_text.tag_config("INFO", foreground="#0369a1")
            self.log_text.tag_config("OK", foreground="#047857")
            self.log_text.tag_config("WARN", foreground="#b45309")
            self.log_text.tag_config("ERROR", foreground="#be123c")
            self.log_text.tag_config("body", foreground="#0f172a")
            self.srt_text.tag_config("idx", foreground="#0369a1")
            self.srt_text.tag_config("time", foreground="#475569")
            self.srt_text.tag_config("cap", foreground="#0f172a")

    def _status_chip(self, parent, text, dot_color):
        chip = ctk.CTkFrame(
            parent,
            corner_radius=12,
            border_width=1,
            border_color=THEME["border"],
            fg_color=THEME["pill_bg"],
        )
        dot = ctk.CTkLabel(chip, text="●", font=("Segoe UI", 10), text_color=dot_color)
        dot.pack(side="left", padx=(8, 4), pady=2)
        lbl = ctk.CTkLabel(chip, text=text, font=("Segoe UI", 11), text_color=THEME["text_muted"])
        lbl.pack(side="left", padx=(0, 10), pady=2)
        return chip

    # ---------- Theme & Navigation Callbacks ----------
    def on_theme_change(self, choice):
        self.appearance_var.set(choice)
        ctk.set_appearance_mode(choice.lower())
        self.after(20, self._apply_console_theme)

    def on_engine_seg_click(self, tab_name):
        target_engine = ENGINE_LABELS.get(tab_name, "Sarvam AI (Cloud)")
        if self.engine_var.get() != target_engine:
            self.engine_var.set(target_engine)

    def sync_engine_segmented(self):
        tab_name = ENGINE_TO_TAB.get(self.engine_var.get(), "Sarvam Cloud")
        try:
            self.engine_seg.set(tab_name)
        except Exception:
            pass

    def toggle_advanced_panel(self):
        self.adv_expanded = not self.adv_expanded
        if self.adv_expanded:
            self.adv_body.pack(fill="x", padx=14, pady=(0, 14))
            self.btn_toggle_adv.configure(text="Hide ▾")
        else:
            self.adv_body.pack_forget()
            self.btn_toggle_adv.configure(text="Show ▸")

    def update_chunk_summary_pill(self):
        try:
            if not self.enable_chunking_var.get():
                self.chunk_summary_pill.configure(text="Full Track")
                return
            sec = self.chunk_len_var.get().strip() or "2"
            vad = "Silence VAD" if self.smart_silence_var.get() else "Fixed Cut"
            self.chunk_summary_pill.configure(text=f"{sec}s • {vad}")
        except Exception:
            pass

    def toggle_key_visibility(self):
        self.key_visible = not self.key_visible
        try:
            self.entry_key.configure(show="" if self.key_visible else "*")
            self.btn_toggle_key.configure(text="Hide" if self.key_visible else "Show")
        except Exception:
            pass

    def update_key_badge(self):
        try:
            has_key = bool(self.key_var.get().strip())
            if has_key:
                self.lbl_key_status.configure(text="Saved", text_color=THEME["emerald"])
            else:
                self.lbl_key_status.configure(text="Required", text_color=THEME["amber"])
        except Exception:
            pass

    def on_console_tab_change(self, tab_label):
        if tab_label.startswith("System"):
            self.console_tab = "logs"
            self.srt_text.grid_forget()
            self.log_text.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        else:
            self.console_tab = "srt"
            self.log_text.grid_forget()
            self.srt_text.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))

    def _update_srt_tab_label(self):
        label = f"SRT Preview ({self.srt_count})"
        try:
            cur_vals = self.console_seg.cget("values")
            if len(cur_vals) == 2 and cur_vals[1] != label:
                was_srt = self.console_tab == "srt"
                self.console_seg.configure(values=["System Logs", label])
                self.console_seg.set(label if was_srt else "System Logs")
        except Exception:
            pass

    def clear_console(self):
        target = self.log_text if self.console_tab == "logs" else self.srt_text
        target.delete("1.0", "end")
        if self.console_tab == "logs":
            self.write_log("Console cleared.", level="INFO")

    def copy_console(self):
        target = self.log_text if self.console_tab == "logs" else self.srt_text
        content = target.get("1.0", "end").strip()
        if content:
            self.clipboard_clear()
            self.clipboard_append(content)
            self.btn_copy_logs.configure(text="Copied!")
            self.after(1200, lambda: self.btn_copy_logs.configure(text="Copy"))

    # ---------- Close Handling ----------
    def on_close(self):
        """Handle window close (X button) — stops worker, cleans temp, closes GUI + terminal."""
        self.cancel_event.set()
        try:
            self.save_settings()
            cleanup_temp()
        except Exception:
            pass
        try:
            self.quit()
            self.destroy()
        except Exception:
            pass
        os._exit(0)

    # ---------- Dynamic Engine Controls ----------
    def toggle_engine_ui(self):
        for widget in self.dynamic_frame.winfo_children():
            widget.destroy()
        engine = self.engine_var.get()
        self.sync_engine_segmented()

        if "Sarvam" in engine:
            self.lbl_engine_mode_badge.configure(text="Cloud API")

            # 1. API Key Row with Show/Hide + Saved status
            row_key = self._form_row(self.dynamic_frame, "API Key:")
            self.entry_key = self._entry(row_key, self.key_var, height=30, show="" if self.key_visible else "*", placeholder="Paste Sarvam API key...")
            self.entry_key.pack(side="left", fill="x", expand=True)

            self.lbl_key_status = ctk.CTkLabel(row_key, text="", font=("Segoe UI", 10, "bold"), width=50)
            self.lbl_key_status.pack(side="left", padx=(6, 4))
            self.update_key_badge()

            self.btn_toggle_key = ctk.CTkButton(
                row_key,
                text="Hide" if self.key_visible else "Show",
                width=48,
                height=30,
                corner_radius=8,
                fg_color=THEME["btn_neutral"],
                hover_color=THEME["btn_neutral_hover"],
                text_color=THEME["text"],
                font=("Segoe UI", 11),
                command=self.toggle_key_visibility,
            )
            self.btn_toggle_key.pack(side="right")

            # 2. Model Row (saaras:v4 vs saaras:v3)
            row_model = self._form_row(self.dynamic_frame, "Model:")
            self.sarvam_model_combo = self._option_menu(row_model, self.sarvam_model_var, SARVAM_MODELS, height=30)
            self.sarvam_model_combo.pack(side="left", fill="x", expand=True)

            # 3. Mode Row
            row_mode = self._form_row(self.dynamic_frame, "Output Mode:")
            self.sarvam_mode_combo = self._option_menu(row_mode, self.sarvam_mode_var, list(SARVAM_MODES.keys()), height=30)
            self.sarvam_mode_combo.pack(side="left", fill="x", expand=True)

            # 4. Plan Row
            row_plan = self._form_row(self.dynamic_frame, "API Plan:")
            self.plan_combo = self._option_menu(
                row_plan,
                self.sarvam_plan_var,
                ["Starter (60 RPM)", "Pro (200 RPM)", "Business (1000 RPM)", "Custom Limit"],
                height=30,
            )
            self.plan_combo.pack(side="left", fill="x", expand=True)

            # 5. Custom RPM Row
            self.row_custom = ctk.CTkFrame(self.dynamic_frame, fg_color="transparent")
            ctk.CTkLabel(
                self.row_custom,
                text="Custom RPM:",
                width=96,
                anchor="w",
                font=("Segoe UI", 12),
                text_color=THEME["text_muted"],
            ).pack(side="left")
            self.entry_custom = self._entry(self.row_custom, self.sarvam_custom_rpm_var, height=30)
            self.entry_custom.pack(side="left", fill="x", expand=True)
            self.update_custom_rpm_visibility()

            self.sarvam_rate_frame.pack(fill="x", pady=(2, 0))

        elif "Whisper" in engine:
            self.lbl_engine_mode_badge.configure(text="Offline PyTorch")
            self.sarvam_rate_frame.pack_forget()

            row_model = self._form_row(self.dynamic_frame, "Model Tier:")
            self.model_combo = self._option_menu(row_model, self.model_var, WHISPER_MODELS, height=30)
            self.model_combo.pack(side="left", fill="x", expand=True)

            status_box = ctk.CTkFrame(
                self.dynamic_frame,
                corner_radius=8,
                border_width=1,
                border_color=THEME["border"],
                fg_color=THEME["bg_input"],
            )
            status_box.pack(fill="x", pady=(6, 6))

            hw = detect_hardware_acceleration()
            hw_text = f"Hardware: {hw['recommended'].upper()}"
            if hw["cuda_available"] and hw["devices"]:
                hw_text += f" ({hw['devices'][0]})"
            self.lbl_hw = ctk.CTkLabel(
                status_box,
                text=hw_text,
                font=("Segoe UI", 11),
                text_color=THEME["text_muted"],
                anchor="w",
            )
            self.lbl_hw.pack(fill="x", padx=10, pady=(6, 2))

            row_status = ctk.CTkFrame(status_box, fg_color="transparent")
            row_status.pack(fill="x", padx=10, pady=(0, 6))
            ctk.CTkLabel(row_status, text="Cache:", font=("Segoe UI", 11, "bold"), text_color=THEME["text_muted"]).pack(side="left")
            self.model_status_label = ctk.CTkLabel(row_status, text="Checking...", text_color=THEME["cyan"], font=("Segoe UI", 11, "bold"))
            self.model_status_label.pack(side="left", padx=6)
            self.update_whisper_status_label()

            self.download_btn = ctk.CTkButton(
                self.dynamic_frame,
                text="Check & Download Model",
                command=self.check_download_model,
                fg_color=THEME["btn_neutral"],
                hover_color=THEME["btn_neutral_hover"],
                text_color=THEME["text"],
                text_color_disabled=THEME["text_disabled"],
                height=32,
                corner_radius=8,
                font=("Segoe UI", 12),
            )
            self.download_btn.pack(fill="x", pady=(2, 0))

        elif "HuggingFace" in engine:
            self.lbl_engine_mode_badge.configure(text="Transformers Hub")
            self.sarvam_rate_frame.pack_forget()

            row_model = self._form_row(self.dynamic_frame, "HF Repo ID:")
            self.entry_hf_model = self._entry(row_model, self.hf_model_var, height=30, placeholder="e.g. ai4bharat/indicwhisper-large")
            self.entry_hf_model.pack(side="left", fill="x", expand=True)

            hw = detect_hardware_acceleration()
            hw_text = f"Device: {hw['recommended'].upper()}"
            if hw["cuda_available"] and hw["devices"]:
                hw_text += f" ({hw['devices'][0]})"
            self.lbl_hw = ctk.CTkLabel(
                self.dynamic_frame,
                text=f"{hw_text}  •  Runs via transformers pipeline",
                font=("Segoe UI", 11),
                text_color=THEME["text_muted"],
                anchor="w",
            )
            self.lbl_hw.pack(fill="x", pady=(6, 0))

    def handle_engine_change(self):
        engine = self.engine_var.get()
        if "Sarvam" in engine:
            self.enable_chunking_var.set(True)
        else:
            self.enable_chunking_var.set(False)
        self.toggle_engine_ui()

    def update_custom_rpm_visibility(self):
        try:
            if self.sarvam_plan_var.get() == "Custom Limit":
                self.row_custom.pack(fill="x", pady=4)
            else:
                self.row_custom.pack_forget()
        except Exception:
            pass

    def update_chunking_controls_visibility(self):
        try:
            if self.enable_chunking_var.get():
                self.chunking_settings_frame.pack(fill="x", pady=(2, 0))
            else:
                self.chunking_settings_frame.pack_forget()
            self.update_chunk_summary_pill()
        except Exception:
            pass

    def update_whisper_status_label(self):
        try:
            model_name = self.model_var.get()
            cached = check_whisper_model_cached(model_name)
            if cached:
                self.model_status_label.configure(text="Cached (Ready)", text_color=THEME["emerald"])
            else:
                self.model_status_label.configure(text="Needs Download", text_color=THEME["rose"])
        except Exception:
            try:
                self.model_status_label.configure(text="Unknown", text_color=THEME["text_muted"])
            except Exception:
                pass

    def check_download_model(self):
        self.download_btn.configure(state="disabled")
        self.model_status_label.configure(text="Checking...", text_color=THEME["cyan"])
        threading.Thread(target=self._check_download_worker, daemon=True).start()

    def _check_download_worker(self):
        model_name = self.model_var.get()
        try:
            self.write_log(f"Checking/Downloading Whisper '{model_name}' model...", level="INFO")
            self.after(0, lambda: self.model_status_label.configure(text="Downloading...", text_color=THEME["cyan"]))

            import whisper
            hw = detect_hardware_acceleration()
            device = hw["recommended"]
            whisper.load_model(model_name, device=device)

            self.write_log(f"Whisper '{model_name}' model is loaded and ready on {device.upper()}.", level="OK")
            self.after(0, lambda: self.model_status_label.configure(text="Cached (Ready)", text_color=THEME["emerald"]))
        except Exception as e:
            self.write_log(f"Error checking/downloading model: {str(e)}", level="ERROR")
            self.after(0, lambda: self.model_status_label.configure(text="Failed to load", text_color=THEME["rose"]))
        finally:
            self.after(0, lambda: self.download_btn.configure(state="normal"))

    # ---------- Persistence ----------
    def load_settings(self):
        try:
            if os.path.exists(CONFIG_FILE):
                with open(CONFIG_FILE, "r") as f:
                    cfg = json.load(f)
                    self.engine_var.set(cfg.get("engine", "Sarvam AI (Cloud)"))
                    self.lang_var.set(cfg.get("lang", "Bengali"))
                    if "key_enc" in cfg:
                        decoded_key = base64.b64decode(cfg["key_enc"].encode()).decode()
                        self.key_var.set(decoded_key)
                    if "model" in cfg:
                        loaded_model = cfg["model"]
                        if loaded_model == "base":
                            loaded_model = "medium"
                        self.model_var.set(loaded_model)
                    if "hf_model" in cfg:
                        self.hf_model_var.set(cfg["hf_model"])
                    self.sarvam_model_var.set(cfg.get("sarvam_model", DEFAULT_SARVAM_MODEL))
                    loaded_mode = cfg.get("sarvam_mode", DEFAULT_SARVAM_MODE)
                    if loaded_mode in SARVAM_MODES.values():
                        for k, v in SARVAM_MODES.items():
                            if v == loaded_mode:
                                loaded_mode = k
                                break
                    if loaded_mode not in SARVAM_MODES:
                        loaded_mode = DEFAULT_SARVAM_MODE
                    self.sarvam_mode_var.set(loaded_mode)
                    self.sarvam_plan_var.set(cfg.get("sarvam_plan", "Starter (60 RPM)"))
                    self.sarvam_custom_rpm_var.set(cfg.get("sarvam_custom_rpm", "60"))

                    loaded_chunk = cfg.get("chunk_len_sec", "2")
                    if loaded_chunk in ["5", "30"]:
                        loaded_chunk = "2"
                    self.chunk_len_var.set(loaded_chunk)
                    self.chunking_mode_var.set(cfg.get("chunking_mode", "throttle"))
                    self.enable_chunking_var.set(cfg.get("enable_chunking", True))
                    self.smart_silence_var.set(cfg.get("smart_silence", True))
                    app_mode = cfg.get("appearance_mode", "System")
                    if app_mode in ("System", "Dark", "Light"):
                        self.appearance_var.set(app_mode)
        except Exception:
            pass

    def save_settings(self):
        try:
            cfg = {
                "engine": self.engine_var.get(),
                "lang": self.lang_var.get(),
                "model": self.model_var.get(),
                "hf_model": self.hf_model_var.get(),
                "sarvam_model": self.sarvam_model_var.get(),
                "sarvam_mode": self.sarvam_mode_var.get(),
                "sarvam_plan": self.sarvam_plan_var.get(),
                "sarvam_custom_rpm": self.sarvam_custom_rpm_var.get(),
                "chunk_len_sec": self.chunk_len_var.get(),
                "chunking_mode": self.chunking_mode_var.get(),
                "enable_chunking": self.enable_chunking_var.get(),
                "smart_silence": self.smart_silence_var.get(),
                "appearance_mode": self.appearance_var.get(),
            }
            key = self.key_var.get().strip()
            if key:
                cfg["key_enc"] = base64.b64encode(key.encode()).decode()
            with open(CONFIG_FILE, "w") as f:
                json.dump(cfg, f)
        except Exception:
            pass

    # ---------- Thread-safe Logging & SRT Preview ----------
    def _infer_log_level(self, msg):
        upper = msg.upper()
        if any(tok in upper for tok in ("FATAL", "ERROR", "FAILED", "EXHAUSTED")):
            return "ERROR"
        if any(tok in upper for tok in ("WAIT", "PACING", "RATE LIMIT", "STOPPED", "WARNING")):
            return "WARN"
        if any(tok in upper for tok in ("SUCCESS", "READY", "LOADED:", "DROPPED:", "CACHED")):
            return "OK"
        return "INFO"

    def write_log(self, msg, level=None):
        ts = time.strftime("%H:%M:%S")
        lvl = level or self._infer_log_level(msg)
        self.log_queue.put((ts, lvl, msg))

    def process_logs(self):
        updated = False
        try:
            while True:
                ts, lvl, msg = self.log_queue.get_nowait()
                self.log_text.insert("end", f"[{ts}] ", "ts")
                self.log_text.insert("end", f"{lvl:<5} ", lvl)
                self.log_text.insert("end", f"{msg}\n", "body")
                updated = True
        except queue.Empty:
            pass

        srt_updated = False
        try:
            while True:
                idx, start_str, end_str, cap_text = self.srt_queue.get_nowait()
                self.srt_text.insert("end", f"{idx}\n", "idx")
                self.srt_text.insert("end", f"{start_str} --> {end_str}\n", "time")
                self.srt_text.insert("end", f"{cap_text}\n\n", "cap")
                self.srt_count += 1
                srt_updated = True
        except queue.Empty:
            pass

        if updated and self.auto_scroll_var.get():
            self.log_text.see("end")
        if srt_updated:
            self._update_srt_tab_label()
            if self.auto_scroll_var.get():
                self.srt_text.see("end")
        if updated or srt_updated:
            self.update_idletasks()

        self.after(100, self.process_logs)

    # ---------- Media Dropzone & File Selection ----------
    def _load_media_file(self, file_path, action_verb="Loaded"):
        self.path_var.set(file_path)
        size_mb = os.path.getsize(file_path) / (1024 * 1024)
        base_name = os.path.basename(file_path)
        ext = os.path.splitext(base_name)[1].lstrip(".").upper() or "MEDIA"

        self.media_ext_badge.configure(text=ext[:4])
        self.media_name_label.configure(text=base_name)
        self.file_info_var.set(f"{size_mb:.2f} MB  •  Probing duration...")

        self.media_empty_frame.pack_forget()
        self.media_loaded_frame.pack(fill="x")
        self.btn_clear_media.pack(side="right")
        self.drop_zone.configure(border_color=THEME["accent"])
        self.progress_meta_label.configure(text=f"Ready: {base_name}")
        self.write_log(f"{action_verb}: {base_name} ({size_mb:.2f} MB)", level="OK")

        # Probe media duration without blocking the UI thread
        def _probe():
            dur = probe_media_duration(file_path)
            info = f"{size_mb:.2f} MB  •  {dur}" if dur else f"{size_mb:.2f} MB"
            self.after(0, lambda: self.file_info_var.set(info) if self.path_var.get() == file_path else None)

        threading.Thread(target=_probe, daemon=True).start()

    def clear_media(self):
        self.path_var.set("")
        self.file_info_var.set("No media file selected")
        self.media_loaded_frame.pack_forget()
        self.media_empty_frame.pack(fill="x", padx=14, pady=16)
        self.btn_clear_media.pack_forget()
        self.drop_zone.configure(border_color=THEME["border_strong"])
        if not self.is_running:
            self.progress_meta_label.configure(text="Select a media file to begin")

    def browse_file(self):
        p = filedialog.askopenfilename(
            filetypes=[("Media", "*.mp4 *.mkv *.mov *.avi *.mp3 *.wav *.m4a *.flac"), ("All", "*.*")]
        )
        if p:
            self._load_media_file(p, action_verb="Loaded")

    def on_file_drop(self, event):
        data = event.data.strip()
        if data.startswith("{"):
            end_brace = data.find("}")
            if end_brace != -1:
                data = data[1:end_brace]
        elif data.startswith('"') and data.endswith('"'):
            data = data[1:-1]

        if os.path.isfile(data):
            self._load_media_file(data, action_verb="Dropped")
        else:
            messagebox.showerror("Error", "Dropped item is not a valid file.")

    # ---------- Pipeline State & Actions ----------
    def set_pipeline_state(self, state, active_step=None, meta_text=None):
        """Update status pill, step indicators, and primary action button."""
        badge_map = {
            "idle": ("READY", THEME["emerald"]),
            "extracting": ("EXTRACTING", THEME["cyan"]),
            "transcribing": ("TRANSCRIBING", THEME["cyan"]),
            "stopping": ("STOPPING...", THEME["amber"]),
            "completed": ("COMPLETED", THEME["emerald"]),
            "stopped": ("STOPPED", THEME["amber"]),
            "failed": ("FAILED", THEME["rose"]),
        }
        label, color = badge_map.get(state, ("READY", THEME["emerald"]))
        self.status_label.configure(text=label, text_color=color)
        if meta_text is not None:
            self.progress_meta_label.configure(text=meta_text)

        step_order = ["extract", "chunk", "transcribe", "export"]
        active_idx = step_order.index(active_step) if active_step in step_order else -1

        for idx, key in enumerate(step_order):
            lbl, title = self.step_labels[key]
            if state == "completed":
                lbl.configure(text=f"✓ {title}", text_color=THEME["emerald"])
            elif state == "idle":
                lbl.configure(text=f"○ {title}", text_color=THEME["text_muted"])
            elif active_idx != -1:
                if idx < active_idx:
                    lbl.configure(text=f"✓ {title}", text_color=THEME["emerald"])
                elif idx == active_idx:
                    lbl.configure(text=f"● {title}", text_color=THEME["cyan"])
                else:
                    lbl.configure(text=f"○ {title}", text_color=THEME["text_muted"])

    def on_primary_action(self):
        if self.is_running:
            self.stop_task()
        else:
            self.start_task()

    def stop_task(self):
        if not self.is_running:
            return
        self.cancel_event.set()
        self.start_btn.configure(state="disabled", text="STOPPING...")
        self.set_pipeline_state("stopping", meta_text="Cancelling current task...")
        self.write_log("Cancellation requested by user...", level="WARN")

    def open_output_srt(self):
        if self.last_output_srt and os.path.isfile(self.last_output_srt):
            try:
                os.startfile(self.last_output_srt)
            except Exception as e:
                messagebox.showerror("Error", f"Could not open SRT file:\n{e}")

    def open_output_folder(self):
        target = self.last_output_srt if (self.last_output_srt and os.path.isfile(self.last_output_srt)) else self.path_var.get().strip()
        folder = os.path.dirname(target) if target else BASE_DIR
        if os.path.isdir(folder):
            try:
                if target and os.path.isfile(target) and sys.platform == "win32":
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
                else:
                    os.startfile(folder)
            except Exception as e:
                messagebox.showerror("Error", f"Could not open folder:\n{e}")

    def start_task(self):
        self.save_settings()
        f = self.path_var.get().strip()
        if not f or not os.path.isfile(f):
            messagebox.showerror("Error", "Select a valid media file first.")
            return

        self.cancel_event.clear()
        self.is_running = True
        self.last_output_srt = None
        self.srt_count = 0
        self.srt_text.delete("1.0", "end")
        self._update_srt_tab_label()
        self.btn_open_srt.configure(state="disabled")

        self.start_btn.configure(
            text="STOP TASK",
            fg_color=THEME["rose"],
            hover_color=THEME["rose_hover"],
            state="normal",
        )
        self.progress.set(0.0)
        self.set_pipeline_state("extracting", active_step="extract", meta_text="Extracting audio via FFmpeg...")
        threading.Thread(target=self.worker, args=(f,), daemon=True).start()

    def ask_fallback(self, event, result_dict):
        msg = (
            "Sarvam AI API rate limit or quota exceeded.\n\n"
            "Would you like to fallback to Local AI (Whisper) to transcribe the remaining chunks?\n"
            "Click 'Yes' to Fallback, or 'No' to STOP the process."
        )
        ans = messagebox.askyesno("API Quota/Limit Exceeded", msg)
        result_dict["fallback"] = ans
        event.set()

    def _sleep_cancelable(self, seconds):
        """Sleep up to `seconds`, waking early if cancel_event is set."""
        if seconds > 0 and self.cancel_event.wait(timeout=seconds):
            raise TaskCancelledError("Task cancelled by user.")

    def worker(self, f):
        cleanup_temp()
        temp_audio = os.path.join(TEMP_DIR, "temp_audio_full.wav")
        start_wall = time.time()
        try:
            self.write_log("Extracting audio...", level="INFO")
            if not extract_audio(f, temp_audio):
                raise Exception("FFmpeg audio extraction failed. Ensure FFmpeg is installed and the media file has an audio track.")
            if self.cancel_event.is_set():
                raise TaskCancelledError("Task cancelled by user.")

            engine = self.engine_var.get()
            lang_code = LANG_MAP[self.lang_var.get()]
            subs = pysrt.SubRipFile()

            audio = AudioSegment.from_wav(temp_audio)
            total_duration_sec = len(audio) / 1000.0
            enable_chunking = self.enable_chunking_var.get()

            # API Request limits config (only relevant for Sarvam)
            plan = self.sarvam_plan_var.get()
            rpm_limit = 60
            if "Starter" in plan:
                rpm_limit = 60
            elif "Pro" in plan:
                rpm_limit = 200
            elif "Business" in plan:
                rpm_limit = 1000
            elif "Custom" in plan:
                try:
                    rpm_limit = int(self.sarvam_custom_rpm_var.get().strip())
                except Exception:
                    rpm_limit = 60

            chunk_len_sec = 2.0
            try:
                chunk_len_sec = float(self.chunk_len_var.get().strip())
            except Exception:
                chunk_len_sec = 2.0

            self.after(0, lambda: self.set_pipeline_state("extracting", active_step="chunk", meta_text="Preparing audio segments..."))

            # Setup chunk length and slicing method
            if enable_chunking:
                if "Sarvam" in engine:
                    audio_chunk_sec = min(28.0, max(1.0, chunk_len_sec))
                    if self.chunking_mode_var.get() == "smart":
                        smart_len = total_duration_sec / rpm_limit
                        audio_chunk_sec = min(28.0, max(audio_chunk_sec, smart_len))
                        self.write_log(f"Smart audio chunk length calculated: {audio_chunk_sec:.2f}s (based on {total_duration_sec:.1f}s duration and {rpm_limit} RPM)")
                    else:
                        self.write_log(f"Using strict front-end chunk length: {audio_chunk_sec:.2f}s")
                else:
                    audio_chunk_sec = max(1.0, chunk_len_sec)
                    self.write_log(f"Using strict front-end chunk length: {audio_chunk_sec:.2f}s")

                chunk_len_ms = int(audio_chunk_sec * 1000)

                if self.smart_silence_var.get():
                    dBFS = audio.dBFS
                    dynamic_thresh = min(-30, max(-50, dBFS - 12))
                    self.write_log(f"Aligning cuts to nearest silence (Threshold: {dynamic_thresh:.1f} dBFS, Audio average: {dBFS:.1f} dBFS)...")
                    chunks = split_audio_smart(audio, chunk_len_ms, silence_thresh=dynamic_thresh)
                else:
                    self.write_log("Using strict fixed-time interval chunking...")
                    chunks = split_audio_fixed(audio, chunk_len_ms)
            else:
                chunks = [{"audio": audio, "start_sec": 0.0, "duration_sec": total_duration_sec}]

            if self.cancel_event.is_set():
                raise TaskCancelledError("Task cancelled by user.")

            total_chunks = len(chunks)
            if "Sarvam" in engine:
                self.write_log(f"Processing {total_chunks} segments via {engine} [{self.sarvam_model_var.get()} | {self.sarvam_mode_var.get()}]...")
            else:
                self.write_log(f"Processing {total_chunks} segments via {engine}...")

            whisper_model = None
            hf_pipe = None
            hw = None
            if "Whisper" in engine:
                import whisper
                hw = detect_hardware_acceleration()
                self.write_log(f"Loading Whisper {self.model_var.get()}...")
                whisper_model = whisper.load_model(self.model_var.get(), device=hw["recommended"])
            elif "HuggingFace" in engine:
                try:
                    from transformers import pipeline
                except ImportError:
                    raise Exception("Please install transformers and torchaudio: pip install transformers torchaudio soundfile")
                hw = detect_hardware_acceleration()
                device = 0 if hw["cuda_available"] else -1
                hf_id = self.hf_model_var.get().strip() or "openai/whisper-base"
                self.write_log(f"Loading HuggingFace Pipeline: {hf_id}...")
                hf_pipe = pipeline("automatic-speech-recognition", model=hf_id, device=device)

            request_times = []
            transcribe_start = time.time()

            for idx, item in enumerate(chunks):
                if self.cancel_event.is_set():
                    raise TaskCancelledError("Task cancelled by user.")

                chunk = item["audio"]
                chunk_start_sec = item["start_sec"]
                chunk_duration_sec = item["duration_sec"]

                # Compute progress & ETA
                pct = (idx + 1) / total_chunks
                eta_str = ""
                if idx > 0:
                    elapsed = time.time() - transcribe_start
                    rem = max(0, int((elapsed / idx) * (total_chunks - idx)))
                    eta_str = f" • ~{rem // 60}:{rem % 60:02d} remaining"
                meta_msg = f"Chunk {idx + 1} / {total_chunks} ({int(pct * 100)}%){eta_str}"
                self.after(0, lambda p=pct, m=meta_msg: (
                    self.progress.set(p),
                    self.set_pipeline_state("transcribing", active_step="transcribe", meta_text=m),
                ))

                c_file = os.path.join(TEMP_DIR, f"temp_c_{idx}.wav")
                chunk.export(c_file, format="wav")

                segments = []
                transcribed = False
                while not transcribed:
                    if self.cancel_event.is_set():
                        raise TaskCancelledError("Task cancelled by user.")

                    if "Sarvam" in engine:
                        now = time.time()
                        request_times = [t for t in request_times if now - t < 60]
                        safe_limit = max(1, rpm_limit - 2)
                        if len(request_times) >= safe_limit:
                            sleep_time = (request_times[0] + 60) - now
                            if sleep_time > 0:
                                self.write_log(f"Rate limit safety: sleeping {sleep_time:.2f}s to respect {rpm_limit} RPM...", level="WARN")
                                self._sleep_cancelable(sleep_time)
                            now = time.time()
                            request_times = [t for t in request_times if now - t < 60]

                        if request_times:
                            pace = 60.0 / rpm_limit
                            time_since_last = now - request_times[-1]
                            if time_since_last < pace:
                                pace_sleep = pace - time_since_last
                                self.write_log(f"Pacing request: sleeping {pace_sleep:.2f}s to prevent burst limits...", level="WARN")
                                self._sleep_cancelable(pace_sleep)
                                now = time.time()

                        request_times.append(now)

                        key = self.key_var.get().strip()
                        sarvam_payload = build_sarvam_payload(
                            model=self.sarvam_model_var.get(),
                            mode=self.sarvam_mode_var.get(),
                            language_code=lang_code,
                            with_timestamps="true",
                        )
                        with open(c_file, "rb") as audio_fp:
                            resp = requests.post(
                                SARVAM_URL,
                                headers={"api-subscription-key": key},
                                data=sarvam_payload,
                                files=[("file", (c_file, audio_fp, "audio/wav"))],
                            )

                        is_rate_limit = False
                        is_hard_quota = False
                        if resp.status_code == 429:
                            is_rate_limit = True
                        elif resp.status_code in [400, 401, 403]:
                            err_msg = resp.text.lower()
                            if "too many requests" in err_msg or "rate limit" in err_msg:
                                is_rate_limit = True
                            elif any(x in err_msg for x in ["quota", "limit exceeded", "credit", "balance"]):
                                is_hard_quota = True

                        if resp.status_code == 200:
                            data = resp.json()
                            segments = parse_sarvam_response(data, chunk_duration_sec=chunk_duration_sec)
                            transcribed = True
                        elif is_rate_limit:
                            self.write_log("API Rate Limit hit (429). Waiting 60s before retrying...", level="WARN")
                            self._sleep_cancelable(60)
                            continue
                        elif is_hard_quota:
                            self.write_log("API hard quota or credit limit exhausted!", level="ERROR")
                            event = threading.Event()
                            result_dict = {"fallback": False}
                            self.after(0, lambda: self.ask_fallback(event, result_dict))
                            event.wait()

                            if result_dict["fallback"]:
                                self.write_log("User selected fallback to Whisper (Local). Switching...", level="WARN")
                                engine = "Whisper (Local)"
                                self.after(0, lambda: self.engine_var.set("Whisper (Local)"))

                                if whisper_model is None:
                                    import whisper
                                    hw = detect_hardware_acceleration()
                                    self.write_log(f"Loading Whisper {self.model_var.get()}...")
                                    whisper_model = whisper.load_model(self.model_var.get(), device=hw["recommended"])
                            else:
                                self.write_log("Process stopped by user.", level="WARN")
                                raise Exception("API hard quota or credit limit exhausted. Process stopped.")
                        else:
                            self.write_log(f"API Error on segment {idx}: {resp.text}", level="ERROR")
                            raise Exception(f"API Error: {resp.text}")
                    elif "Whisper" in engine:
                        res = whisper_model.transcribe(
                            c_file,
                            language=lang_code[:2],
                            task="transcribe",
                            initial_prompt="A professional and accurate transcription with proper punctuation and capitalization.",
                        )
                        segments = [
                            {"text": s["text"], "start_time_seconds": s["start"], "end_time_seconds": s["end"]}
                            for s in res.get("segments", [])
                        ]
                        transcribed = True
                    elif "HuggingFace" in engine:
                        gen_kwargs = {"task": "transcribe"}
                        if "whisper" in hf_id.lower():
                            gen_kwargs["language"] = lang_code[:2]

                        res = hf_pipe(c_file, return_timestamps=True, generate_kwargs=gen_kwargs)
                        segments = []
                        for c in res.get("chunks", []):
                            ts = c.get("timestamp", (0.0, chunk_duration_sec))
                            end_t = ts[1] if ts[1] is not None else chunk_duration_sec
                            segments.append({
                                "text": c["text"],
                                "start_time_seconds": ts[0] if ts[0] is not None else 0.0,
                                "end_time_seconds": end_t,
                            })
                        if not segments and "text" in res:
                            segments.append({"text": res["text"], "start_time_seconds": 0.0, "end_time_seconds": chunk_duration_sec})
                        transcribed = True

                if os.path.exists(c_file):
                    os.remove(c_file)

                for s in segments:
                    text = s["text"].strip()
                    if text:
                        start = chunk_start_sec + s["start_time_seconds"]
                        end = chunk_start_sec + s["end_time_seconds"]
                        item_srt = pysrt.SubRipItem(
                            index=len(subs) + 1,
                            start=pysrt.SubRipTime(seconds=start),
                            end=pysrt.SubRipTime(seconds=end),
                            text=text,
                        )
                        subs.append(item_srt)
                        self.srt_queue.put((item_srt.index, str(item_srt.start), str(item_srt.end), text))

                self.write_log(f"Chunk {idx + 1}/{total_chunks} → {len(segments)} segments parsed", level="OK")

            self.after(0, lambda: self.set_pipeline_state("transcribing", active_step="export", meta_text="Saving SRT file..."))
            out = os.path.splitext(f)[0] + ".srt"
            subs.save(out, encoding="utf-8")
            elapsed_total = time.time() - start_wall
            self.last_output_srt = out

            self.write_log(f"SUCCESS: {os.path.basename(out)} ({len(subs)} captions in {elapsed_total:.1f}s)", level="OK")
            self.after(0, lambda n=len(subs), e=elapsed_total: (
                self.progress.set(1.0),
                self.set_pipeline_state("completed", meta_text=f"{total_chunks}/{total_chunks} chunks • {n} captions saved in {e:.1f}s"),
                self.btn_open_srt.configure(state="normal"),
            ))
        except TaskCancelledError:
            self.write_log("Task stopped by user.", level="WARN")
            self.after(0, lambda: self.set_pipeline_state("stopped", meta_text="Stopped before completion"))
        except Exception as e:
            self.write_log(f"FATAL: {str(e)}", level="ERROR")
            self.after(0, lambda: self.set_pipeline_state("failed", meta_text="Task failed — check System Logs"))
        finally:
            self.is_running = False
            cleanup_temp()
            self.after(0, lambda: self.start_btn.configure(
                state="normal",
                text="START TRANSCRIPTION",
                fg_color=THEME["accent"],
                hover_color=THEME["accent_hover"],
            ))


def main():
    app = STCGui()
    app.mainloop()


if __name__ == "__main__":
    main()
