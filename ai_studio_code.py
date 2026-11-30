"""
AirDraw — Real-Time Touchless Air Drawing in Python
Made by Shivanshu
Powered by OpenCV and Google MediaPipe Hands.

Features:
- Launch Splash Screen with "Made by Shivanshu" attribution
- Hand Detection Sensitivity Trackbar (10%–100%) + [ / ] shortcuts
- Subtle Synthetic Audio Feedback (Web-style sine tones via stdlib) + [A] Mute toggle
- Index Finger Up: Freehand drawing
- 2 Fingers (Peace Sign): Hover / move cursor without drawing
- Closed Fist: Lift pen / pause
- Open Palm (All 5 Fingers): Hold 1.2s to cleanly wipe canvas
- Both Hands Index + Thumb: Perfect Square of side 4.0 cm (hold 0.75s to stamp)
- Right Hand Middle Finger: Perfect Circle of radius 3.0 cm (hold 0.75s to stamp)
- Undo / Redo history ([Z] / [Y]), Multi-Finger mode ([M]), Save PNG ([S])
"""

import cv2
import mediapipe as mp
import numpy as np
import time
import math
import io
import wave
import struct
import platform
import subprocess
import tempfile
import os
import threading

# ==============================================================================
# CALIBRATION CONSTANTS (Standard 96 DPI screen: 1 cm ≈ 37.795 px)
# ==============================================================================
STANDARD_PX_PER_CM = 37.79527559
SQUARE_SIDE_CM = 4.0
CIRCLE_RADIUS_CM = 3.0
SQUARE_SIDE_PX = int(round(SQUARE_SIDE_CM * STANDARD_PX_PER_CM))       # ~151 px
CIRCLE_RADIUS_PX = int(round(CIRCLE_RADIUS_CM * STANDARD_PX_PER_CM))   # ~113 px

WINDOW_NAME = "AirDraw — Real-Time Air Drawing (Made by Shivanshu)"

PALETTE = [
    ("Cyan", (212, 182, 6)),         # BGR for #06b6d4
    ("Neon Pink", (94, 63, 244)),    # BGR for #f43f5e
    ("Green", (129, 185, 16)),       # BGR for #10b981
    ("Amber", (11, 158, 245)),       # BGR for #f59e0b
    ("Violet", (247, 85, 168)),      # BGR for #a855f7
    ("White", (255, 255, 255)),
]

FINGER_COLORS = {
    "thumb": (247, 85, 168),
    "index": (212, 182, 6),
    "middle": (94, 63, 244),
    "ring": (129, 185, 16),
    "pinky": (11, 158, 245),
}


# ==============================================================================
# SYNTHETIC SOUND EFFECT ENGINE (ZERO EXTERNAL DEPENDENCIES)
# ==============================================================================
class SoundEngine:
    """Generates and plays short, subtle synthetic sine tones asynchronously."""

    def __init__(self):
        self.enabled = True
        self.last_stroke_time = 0.0
        self.last_gesture_time = 0.0
        self.last_clear_time = 0.0
        self.system = platform.system()
        self._cache = {}
        self._tmp_files = []

    def _build_wav_bytes(self, freq_start, freq_end, duration_sec, volume=0.14):
        key = (freq_start, freq_end, duration_sec, volume)
        if key in self._cache:
            return self._cache[key]

        sample_rate = 22050
        n_samples = max(1, int(sample_rate * duration_sec))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)

            frames = bytearray()
            phase = 0.0
            for i in range(n_samples):
                t = i / n_samples
                freq = freq_start + (freq_end - freq_start) * t
                phase += 2.0 * math.pi * freq / sample_rate
                env = min(1.0, i / max(1, int(sample_rate * 0.008))) * ((1.0 - t) ** 1.6)
                sample = int(max(-1.0, min(1.0, math.sin(phase) * volume * env)) * 32767)
                frames.extend(struct.pack("<h", sample))
            wf.writeframes(bytes(frames))

        data = buf.getvalue()
        self._cache[key] = data
        return data

    def _play_async(self, freq_start, freq_end, duration_sec, volume=0.14):
        if not self.enabled:
            return
        wav_bytes = self._build_wav_bytes(freq_start, freq_end, duration_sec, volume)

        def worker():
            try:
                if self.system == "Windows":
                    import winsound
                    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
                else:
                    fd, path = tempfile.mkstemp(suffix=".wav", prefix="airdraw_")
                    os.close(fd)
                    with open(path, "wb") as f:
                        f.write(wav_bytes)
                    self._tmp_files.append(path)
                    if self.system == "Darwin":
                        subprocess.run(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    else:
                        for player in ("paplay", "aplay"):
                            try:
                                res = subprocess.run([player, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                                if res.returncode == 0:
                                    break
                            except FileNotFoundError:
                                continue
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def play_stroke_start(self):
        now = time.time()
        if now - self.last_stroke_time < 0.12:
            return
        self.last_stroke_time = now
        self._play_async(540, 740, 0.06, 0.12)

    def play_gesture_recognized(self, gesture_key):
        now = time.time()
        if now - self.last_gesture_time < 0.22:
            return
        self.last_gesture_time = now

        if gesture_key == "drawing":
            self._play_async(640, 780, 0.055, 0.10)
        elif gesture_key == "hover":
            self._play_async(440, 480, 0.05, 0.08)
        elif gesture_key == "open_palm":
            self._play_async(392, 523, 0.09, 0.10)
        elif gesture_key == "fist":
            self._play_async(240, 170, 0.05, 0.09)
        elif gesture_key in ("square_4cm", "circle_3cm"):
            self._play_async(587, 784, 0.08, 0.11)

    def play_shape_stamped(self):
        self._play_async(587, 880, 0.14, 0.14)

    def play_canvas_cleared(self):
        now = time.time()
        if now - self.last_clear_time < 0.25:
            return
        self.last_clear_time = now
        self._play_async(540, 190, 0.18, 0.15)

    def play_history_step(self, direction):
        if direction == "undo":
            self._play_async(430, 310, 0.045, 0.09)
        else:
            self._play_async(310, 460, 0.045, 0.09)


# ==============================================================================
# FILTERING & SENSITIVITY-CALIBRATED GESTURE CLASSIFIER
# ==============================================================================
class EMAFilter:
    def __init__(self, alpha=0.55):
        self.alpha = alpha
        self.prev_x = None
        self.prev_y = None
        self.last_pt = None

    def filter(self, x, y):
        if self.prev_x is None or self.prev_y is None:
            self.prev_x, self.prev_y = x, y
            return int(round(x)), int(round(y))

        dist = math.hypot(x - self.prev_x, y - self.prev_y)
        dynamic_alpha = min(0.85, max(0.25, self.alpha + dist * 0.008))

        smooth_x = dynamic_alpha * x + (1.0 - dynamic_alpha) * self.prev_x
        smooth_y = dynamic_alpha * y + (1.0 - dynamic_alpha) * self.prev_y
        self.prev_x, self.prev_y = smooth_x, smooth_y

        return int(round(smooth_x)), int(round(smooth_y))

    def reset(self):
        self.prev_x = None
        self.prev_y = None
        self.last_pt = None


def distance(p1, p2):
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def detect_extended_fingers(landmarks, w, h, sensitivity=65):
    sens_norm = min(1.0, max(0.1, sensitivity / 100.0))
    finger_margin = 1.24 - sens_norm * 0.20
    thumb_wrist_margin = 1.12 - sens_norm * 0.11
    thumb_palm_margin = 0.72 - sens_norm * 0.16

    pts = [(int(lm.x * w), int(lm.y * h)) for lm in landmarks]
    wrist = pts[0]
    middle_mcp = pts[9]
    palm_scale = max(10, distance(wrist, middle_mcp))

    def is_finger_extended(tip_idx, pip_idx, mcp_idx):
        tip = pts[tip_idx]
        pip = pts[pip_idx]
        mcp = pts[mcp_idx]
        return distance(tip, wrist) > distance(pip, wrist) and distance(tip, mcp) > distance(pip, mcp) * finger_margin

    index = is_finger_extended(8, 6, 5)
    middle = is_finger_extended(12, 10, 9)
    ring = is_finger_extended(16, 14, 13)
    pinky = is_finger_extended(20, 18, 17)

    thumb_tip = pts[4]
    thumb_ip = pts[3]
    thumb = (
        distance(thumb_tip, wrist) > distance(thumb_ip, wrist) * thumb_wrist_margin
        and distance(thumb_tip, pts[5]) > palm_scale * thumb_palm_margin
    )

    count = sum([thumb, index, middle, ring, pinky])
    return {
        "thumb": thumb,
        "index": index,
        "middle": middle,
        "ring": ring,
        "pinky": pinky,
        "count": count,
        "pts": pts,
    }


def classify_hand_gesture(fingers):
    cnt = fingers["count"]

    if cnt == 5 or (fingers["thumb"] and fingers["index"] and fingers["middle"] and fingers["ring"] and fingers["pinky"]):
        return "open_palm"

    if cnt == 0 or (not fingers["index"] and not fingers["middle"] and not fingers["ring"] and not fingers["pinky"]):
        return "fist"

    if fingers["index"] and not fingers["middle"] and not fingers["ring"] and not fingers["pinky"]:
        return "drawing"

    if fingers["index"] and fingers["middle"] and not fingers["ring"] and not fingers["pinky"]:
        return "hover"

    if fingers["index"]:
        return "hover"

    return "fist"


# ==============================================================================
# LAUNCH SPLASH SCREEN (MADE BY SHIVANSHU)
# ==============================================================================
def show_splash_screen(width=1280, height=720, duration=2.2):
    start = time.time()
    while True:
        elapsed = time.time() - start
        progress = min(1.0, elapsed / duration)

        splash = np.full((height, width, 3), (23, 15, 11), dtype=np.uint8)

        overlay = splash.copy()
        cv2.circle(overlay, (width // 2, height // 2), 230, (90, 70, 15), -1)
        splash = cv2.addWeighted(overlay, 0.35, splash, 0.65, 0)

        cx, cy = width // 2, height // 2 - 75
        cv2.rectangle(splash, (cx - 42, cy - 42), (cx + 42, cy + 42), (212, 182, 6), 2)
        cv2.circle(splash, (cx, cy), 22, (180, 100, 244), 2)
        cv2.circle(splash, (cx, cy), 4, (255, 255, 255), -1)

        title = "AirDraw Studio"
        (tw, _), _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_DUPLEX, 1.5, 2)
        cv2.putText(splash, title, ((width - tw) // 2, height // 2 + 10),
                    cv2.FONT_HERSHEY_DUPLEX, 1.5, (255, 255, 255), 2, cv2.LINE_AA)

        maker = "MADE BY SHIVANSHU"
        (mw, _), _ = cv2.getTextSize(maker, cv2.FONT_HERSHEY_SIMPLEX, 0.68, 2)
        cv2.putText(splash, maker, ((width - mw) // 2, height // 2 + 52),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.68, (230, 210, 60), 2, cv2.LINE_AA)

        bar_w = 260
        bar_x = (width - bar_w) // 2
        bar_y = height // 2 + 88
        cv2.rectangle(splash, (bar_x, bar_y), (bar_x + bar_w, bar_y + 6), (45, 50, 65), -1)
        fill_w = max(4, int(bar_w * progress))
        cv2.rectangle(splash, (bar_x, bar_y), (bar_x + fill_w, bar_y + 6), (212, 182, 6), -1)

        sub = "Press any key to enter studio..."
        (sw, _), _ = cv2.getTextSize(sub, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        cv2.putText(splash, sub, ((width - sw) // 2, bar_y + 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (148, 163, 184), 1, cv2.LINE_AA)

        cv2.imshow(WINDOW_NAME, splash)
        key = cv2.waitKey(16) & 0xFF
        if key != 255 or progress >= 1.0:
            break


def create_hands_detector(mp_hands, sensitivity):
    sens_norm = min(1.0, max(0.1, sensitivity / 100.0))
    confidence = round(0.82 - sens_norm * 0.54, 2)
    return mp_hands.Hands(
        static_image_mode=False,
        max_num_hands=2,
        min_detection_confidence=confidence,
        min_tracking_confidence=confidence,
    )


def main():
    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW_NAME, 1280, 720)

    sensitivity_state = {"value": 65, "applied": 65}

    def on_sensitivity_change(val):
        sensitivity_state["value"] = max(10, int(val))

    cv2.createTrackbar("Sensitivity %", WINDOW_NAME, 65, 100, on_sensitivity_change)
    cv2.setTrackbarMin("Sensitivity %", WINDOW_NAME, 10)

    show_splash_screen(1280, 720)

    cap = cv2.VideoCapture(0)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

    if not cap.isOpened():
        print("[Error] Could not open webcam.")
        return

    mp_hands = mp.solutions.hands
    hands_detector = create_hands_detector(mp_hands, sensitivity_state["value"])
    mp_draw = mp.solutions.drawing_utils
    sound_engine = SoundEngine()

    canvas = None
    undo_stack = []
    redo_stack = []
    color_idx = 0
    brush_thickness = 6
    blend_alpha = 0.85
    multi_finger_mode = False

    filters = {}
    open_palm_start_time = None
    open_palm_duration_needed = 1.2

    shape_hold_start = None
    last_shape_type = None
    shape_cooldown_until = 0.0
    last_gesture_key = "none"

    prev_time = time.time()
    fps = 0

    def push_undo_snapshot():
        if canvas is not None:
            undo_stack.append(canvas.copy())
            if len(undo_stack) > 25:
                undo_stack.pop(0)
            redo_stack.clear()

    print("\n--- AirDraw Active (Made by Shivanshu) ---")
    print("Controls:")
    print("  Index Finger: Draw | Two Fingers: Hover | Fist: Lift Pen")
    print("  Open Palm (5 Fingers): Hold 1.2s to clear canvas")
    print("  Dual-Hand Index + Thumb: 4.0 cm Square | Right Middle Finger: 3.0 cm Circle")
    print("  [1-6]: Color | [[ / ]]: Sensitivity | [A]: Mute/Unmute Audio | [Z/Y]: Undo/Redo")
    print("  [M]: Multi-Finger | [C]: Clear | [S]: Save PNG | [+/-]: Brush Size | [Q]: Quit\n")

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame = cv2.flip(frame, 1)
        h, w, _ = frame.shape

        if canvas is None:
            canvas = np.zeros((h, w, 3), dtype=np.uint8)

        current_sens = sensitivity_state["value"]
        if abs(current_sens - sensitivity_state["applied"]) >= 5:
            hands_detector.close()
            hands_detector = create_hands_detector(mp_hands, current_sens)
            sensitivity_state["applied"] = current_sens

        sens_norm = min(1.0, max(0.1, current_sens / 100.0))
        min_point_step = max(0.4, 3.0 - sens_norm * 2.5)

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = hands_detector.process(rgb_frame)

        detected_hands = []
        now = time.time()

        if results.multi_hand_landmarks:
            for idx, hand_lms in enumerate(results.multi_hand_landmarks):
                handedness_label = results.multi_handedness[idx].classification[0].label
                screen_hand = "Right" if handedness_label == "Left" else "Left"

                finger_state = detect_extended_fingers(hand_lms.landmark, w, h, current_sens)
                gesture = classify_hand_gesture(finger_state)

                pts = finger_state["pts"]
                wrist = pts[0]
                middle_mcp = pts[9]
                palm_center = ((wrist[0] + middle_mcp[0]) // 2, (wrist[1] + middle_mcp[1]) // 2)

                detected_hands.append({
                    "id": f"hand-{idx}",
                    "handedness": screen_hand,
                    "landmarks": hand_lms,
                    "pts": pts,
                    "fingers": finger_state,
                    "gesture": gesture,
                    "palm_center": palm_center,
                    "index_tip": pts[8],
                    "thumb_tip": pts[4],
                    "middle_tip": pts[12],
                })

                mp_draw.draw_landmarks(
                    frame,
                    hand_lms,
                    mp_hands.HAND_CONNECTIONS,
                    mp_draw.DrawingSpec(color=(80, 200, 255), thickness=2, circle_radius=3),
                    mp_draw.DrawingSpec(color=(220, 160, 60), thickness=2),
                )

        current_color = PALETTE[color_idx][1]

        # 1. Open Palm Clear Detection
        open_palm_active = False
        for hand in detected_hands:
            if hand["gesture"] == "open_palm":
                open_palm_active = True
                palm_x, palm_y = hand["palm_center"]

                for tip_idx in [4, 8, 12, 16, 20]:
                    cv2.circle(frame, hand["pts"][tip_idx], 8, (0, 255, 0), -1)

                if open_palm_start_time is None:
                    open_palm_start_time = now

                elapsed = now - open_palm_start_time
                progress = min(1.0, elapsed / open_palm_duration_needed)

                cv2.circle(frame, (palm_x, palm_y), 45, (80, 80, 80), 2)
                end_angle = int(360 * progress)
                cv2.ellipse(frame, (palm_x, palm_y), (45, 45), -90, 0, end_angle, (0, 255, 255), 4)
                cv2.putText(frame, f"CLEARING {int(progress * 100)}%", (palm_x - 55, palm_y + 65),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1, cv2.LINE_AA)

                if progress >= 1.0:
                    push_undo_snapshot()
                    canvas = np.zeros((h, w, 3), dtype=np.uint8)
                    open_palm_start_time = None
                    sound_engine.play_canvas_cleared()
                    cv2.putText(frame, "CANVAS CLEARED!", (w // 2 - 120, h // 2),
                                cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2, cv2.LINE_AA)
                break

        if not open_palm_active:
            open_palm_start_time = None

        # 2. Geometric Shape Gestures
        active_shape = None

        if len(detected_hands) >= 2:
            sorted_hands = sorted(detected_hands, key=lambda d: d["palm_center"][0])
            h_left, h_right = sorted_hands[0], sorted_hands[1]

            left_ok = h_left["fingers"]["index"] and h_left["fingers"]["thumb"] and h_left["gesture"] != "open_palm"
            right_ok = h_right["fingers"]["index"] and h_right["fingers"]["thumb"] and h_right["gesture"] != "open_palm"

            if left_ok and right_ok:
                l_idx, l_thm = h_left["index_tip"], h_left["thumb_tip"]
                r_idx, r_thm = h_right["index_tip"], h_right["thumb_tip"]

                cx = int((l_idx[0] + l_thm[0] + r_idx[0] + r_thm[0]) / 4)
                cy = int((l_idx[1] + l_thm[1] + r_idx[1] + r_thm[1]) / 4)
                active_shape = {
                    "type": "square_4cm",
                    "center": (cx, cy),
                    "side": SQUARE_SIDE_PX,
                    "fingers": [l_idx, l_thm, r_idx, r_thm],
                }

        if active_shape is None and len(detected_hands) > 0:
            right_candidates = [hd for hd in detected_hands if hd["handedness"] == "Right"]
            target_hand = right_candidates[0] if right_candidates else sorted(detected_hands, key=lambda d: d["palm_center"][0])[-1]

            f_state = target_hand["fingers"]
            if f_state["middle"] and not f_state["ring"] and not f_state["pinky"] and f_state["count"] <= 3:
                active_shape = {
                    "type": "circle_3cm",
                    "center": target_hand["middle_tip"],
                    "radius": CIRCLE_RADIUS_PX,
                }

        next_gesture_key = "none"
        if active_shape:
            next_gesture_key = active_shape["type"]
        elif detected_hands:
            if any(hd["gesture"] == "open_palm" for hd in detected_hands):
                next_gesture_key = "open_palm"
            elif any(hd["gesture"] == "drawing" for hd in detected_hands) or (
                multi_finger_mode and any(hd["fingers"]["count"] > 0 for hd in detected_hands)
            ):
                next_gesture_key = "drawing"
            elif any(hd["gesture"] == "hover" for hd in detected_hands):
                next_gesture_key = "hover"
            else:
                next_gesture_key = "fist"

        if next_gesture_key != last_gesture_key:
            if next_gesture_key != "none":
                sound_engine.play_gesture_recognized(next_gesture_key)
            last_gesture_key = next_gesture_key

        if active_shape:
            stamping_progress = 0.0
            if now >= shape_cooldown_until:
                if last_shape_type != active_shape["type"]:
                    shape_hold_start = now
                    last_shape_type = active_shape["type"]

                elapsed_shape = now - (shape_hold_start or now)
                stamping_progress = min(1.0, elapsed_shape / 0.75)

                if stamping_progress >= 1.0:
                    push_undo_snapshot()
                    if active_shape["type"] == "square_4cm":
                        cx, cy = active_shape["center"]
                        half = active_shape["side"] // 2
                        cv2.rectangle(canvas, (cx - half, cy - half), (cx + half, cy + half), current_color, brush_thickness + 2)
                        cv2.rectangle(canvas, (cx - half, cy - half), (cx + half, cy + half), (255, 255, 255), max(1, brush_thickness // 2))
                    else:
                        cx, cy = active_shape["center"]
                        r = active_shape["radius"]
                        cv2.circle(canvas, (cx, cy), r, current_color, brush_thickness + 2)
                        cv2.circle(canvas, (cx, cy), r, (255, 255, 255), max(1, brush_thickness // 2))

                    sound_engine.play_shape_stamped()
                    shape_cooldown_until = now + 1.2
                    shape_hold_start = None
                    last_shape_type = None
                    stamping_progress = 0.0

            if active_shape["type"] == "square_4cm":
                cx, cy = active_shape["center"]
                half = active_shape["side"] // 2
                x1, y1 = cx - half, cy - half
                x2, y2 = cx + half, cy + half

                cv2.rectangle(frame, (x1, y1), (x2, y2), current_color, 2)
                bracket_len = 18
                for bx, by, dx, dy in [(x1, y1, 1, 1), (x2, y1, -1, 1), (x2, y2, -1, -1), (x1, y2, 1, -1)]:
                    cv2.line(frame, (bx, by), (bx + dx * bracket_len, by), current_color, 3)
                    cv2.line(frame, (bx, by), (bx, by + dy * bracket_len), current_color, 3)

                cv2.drawMarker(frame, (cx, cy), (255, 255, 255), cv2.MARKER_CROSS, 14, 1)
                for f_pt in active_shape["fingers"]:
                    cv2.line(frame, f_pt, (cx, cy), (180, 180, 180), 1, cv2.LINE_AA)

                cv2.putText(frame, f"PERFECT SQUARE {SQUARE_SIDE_CM:.1f} cm", (cx - 75, y1 - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
                status_txt = f"STAMPING ({int(stamping_progress * 100)}%)" if stamping_progress > 0 else "HOLD STILL 0.75s TO STAMP"
                cv2.putText(frame, status_txt, (cx - 85, y2 + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                            (0, 255, 0) if stamping_progress > 0 else (255, 200, 0), 1, cv2.LINE_AA)

            elif active_shape["type"] == "circle_3cm":
                cx, cy = active_shape["center"]
                r = active_shape["radius"]

                cv2.circle(frame, (cx, cy), r, current_color, 2)
                tick = 10
                cv2.line(frame, (cx, cy - r - tick), (cx, cy - r + tick), (255, 255, 255), 2)
                cv2.line(frame, (cx, cy + r - tick), (cx, cy + r + tick), (255, 255, 255), 2)
                cv2.line(frame, (cx - r - tick, cy), (cx - r + tick, cy), (255, 255, 255), 2)
                cv2.line(frame, (cx + r - tick, cy), (cx + r + tick, cy), (255, 255, 255), 2)
                cv2.circle(frame, (cx, cy), 4, (255, 255, 255), -1)
                cv2.line(frame, (cx, cy), (cx + r, cy), (200, 200, 200), 1)

                cv2.putText(frame, f"PERFECT CIRCLE r = {CIRCLE_RADIUS_CM:.1f} cm", (cx - 85, cy - r - 12),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
                status_txt = f"STAMPING ({int(stamping_progress * 100)}%)" if stamping_progress > 0 else "RIGHT MIDDLE FINGER: HOLD TO STAMP"
                cv2.putText(frame, status_txt, (cx - 110, cy + r + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                            (0, 255, 0) if stamping_progress > 0 else (255, 200, 0), 1, cv2.LINE_AA)
        else:
            shape_hold_start = None
            last_shape_type = None

        # 3. Freehand Drawing Pipeline
        active_stream_keys = set()

        if not active_shape and not open_palm_active:
            for hand in detected_hands:
                if hand["gesture"] == "fist":
                    continue

                if multi_finger_mode:
                    for f_name in ["thumb", "index", "middle", "ring", "pinky"]:
                        if hand["fingers"][f_name]:
                            stream_key = f"{hand['id']}_{f_name}"
                            active_stream_keys.add(stream_key)

                            tip_idx = {"thumb": 4, "index": 8, "middle": 12, "ring": 16, "pinky": 20}[f_name]
                            raw_x, raw_y = hand["pts"][tip_idx]

                            if stream_key not in filters:
                                filters[stream_key] = EMAFilter()

                            sx, sy = filters[stream_key].filter(raw_x, raw_y)
                            f_color = FINGER_COLORS[f_name]

                            if filters[stream_key].last_pt is None:
                                push_undo_snapshot()
                                sound_engine.play_stroke_start()
                                filters[stream_key].last_pt = (sx, sy)
                            else:
                                prev = filters[stream_key].last_pt
                                if math.hypot(sx - prev[0], sy - prev[1]) > min_point_step:
                                    cv2.line(canvas, prev, (sx, sy), f_color, brush_thickness, cv2.LINE_AA)
                                    filters[stream_key].last_pt = (sx, sy)
                            cv2.circle(frame, (sx, sy), brush_thickness + 2, f_color, -1)
                else:
                    if hand["gesture"] == "drawing":
                        stream_key = f"{hand['id']}_index"
                        active_stream_keys.add(stream_key)

                        raw_x, raw_y = hand["index_tip"]
                        if stream_key not in filters:
                            filters[stream_key] = EMAFilter()

                        sx, sy = filters[stream_key].filter(raw_x, raw_y)

                        if filters[stream_key].last_pt is None:
                            push_undo_snapshot()
                            sound_engine.play_stroke_start()
                            filters[stream_key].last_pt = (sx, sy)
                        else:
                            prev = filters[stream_key].last_pt
                            if math.hypot(sx - prev[0], sy - prev[1]) > min_point_step:
                                cv2.line(canvas, prev, (sx, sy), current_color, brush_thickness, cv2.LINE_AA)
                                filters[stream_key].last_pt = (sx, sy)

                        cv2.circle(frame, (sx, sy), brush_thickness + 4, current_color, 2)
                        cv2.circle(frame, (sx, sy), 3, (255, 255, 255), -1)

                    elif hand["gesture"] == "hover":
                        hx, hy = hand["index_tip"]
                        cv2.circle(frame, (hx, hy), 8, (255, 255, 0), 1)
                        cv2.drawMarker(frame, (hx, hy), (255, 255, 0), cv2.MARKER_CROSS, 12, 1)

        for key_id in list(filters.keys()):
            if key_id not in active_stream_keys:
                filters[key_id].reset()

        # 4. Transparent Overlay Blending (cv2.addWeighted)
        canvas_gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY)
        _, mask = cv2.threshold(canvas_gray, 10, 255, cv2.THRESH_BINARY)
        inv_mask = cv2.bitwise_not(mask)

        frame_bg = cv2.bitwise_and(frame, frame, mask=inv_mask)
        frame_fg = cv2.bitwise_and(frame, frame, mask=mask)
        canvas_fg = cv2.bitwise_and(canvas, canvas, mask=mask)
        blended_drawing = cv2.addWeighted(canvas_fg, blend_alpha, frame_fg, 1.0 - blend_alpha, 0)

        output_frame = cv2.add(frame_bg, blended_drawing)

        # 5. Top Bar HUD
        fps = int(1.0 / max(0.001, (now - prev_time)))
        prev_time = now

        cv2.rectangle(output_frame, (0, 0), (w, 46), (15, 15, 20), -1)
        cv2.line(output_frame, (0, 46), (w, 46), (40, 40, 45), 1)

        active_color_name = PALETTE[color_idx][0]
        mode_text = "MULTI" if multi_finger_mode else "SINGLE"
        audio_text = "ON" if sound_engine.enabled else "OFF"
        hud_str = (
            f"AirDraw (Shivanshu) | FPS:{fps} | {active_color_name} {brush_thickness}px | "
            f"Mode:{mode_text} | Sens:{current_sens}% | Audio:{audio_text}"
        )
        cv2.putText(output_frame, hud_str, (15, 29), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (220, 220, 220), 1, cv2.LINE_AA)

        cv2.circle(output_frame, (w - 30, 23), 10, current_color, -1)
        cv2.circle(output_frame, (w - 30, 23), 11, (255, 255, 255), 1)

        hint_str = "[1-6]:Color | [[/]]:Sensitivity | [A]:Audio | [Z/Y]:Undo/Redo | [M]:Multi | [C]:Clear | [S]:Save | [Q]:Quit"
        cv2.putText(output_frame, hint_str, (15, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (165, 175, 190), 1, cv2.LINE_AA)

        cv2.imshow(WINDOW_NAME, output_frame)

        key = cv2.waitKey(1) & 0xFF
        if key == ord('q') or key == 27:
            break
        elif key == ord('c'):
            push_undo_snapshot()
            canvas = np.zeros((h, w, 3), dtype=np.uint8)
            sound_engine.play_canvas_cleared()
        elif key == ord('z') and undo_stack:
            redo_stack.append(canvas.copy())
            canvas = undo_stack.pop()
            sound_engine.play_history_step("undo")
        elif key == ord('y') and redo_stack:
            undo_stack.append(canvas.copy())
            canvas = redo_stack.pop()
            sound_engine.play_history_step("redo")
        elif key == ord('a'):
            sound_engine.enabled = not sound_engine.enabled
            if sound_engine.enabled:
                sound_engine.play_history_step("redo")
        elif key == ord('m'):
            multi_finger_mode = not multi_finger_mode
        elif key == ord('['):
            new_s = max(10, current_sens - 5)
            sensitivity_state["value"] = new_s
            cv2.setTrackbarPos("Sensitivity %", WINDOW_NAME, new_s)
        elif key == ord(']'):
            new_s = min(100, current_sens + 5)
            sensitivity_state["value"] = new_s
            cv2.setTrackbarPos("Sensitivity %", WINDOW_NAME, new_s)
        elif key == ord('s'):
            filename = f"airdraw_{int(time.time())}.png"
            cv2.imwrite(filename, canvas)
            print(f"[Saved] Artwork saved to {filename}")
        elif key in [ord('1'), ord('2'), ord('3'), ord('4'), ord('5'), ord('6')]:
            color_idx = (key - ord('1')) % len(PALETTE)
        elif key == ord('+') or key == ord('='):
            brush_thickness = min(32, brush_thickness + 2)
        elif key == ord('-') or key == ord('_'):
            brush_thickness = max(2, brush_thickness - 2)

    hands_detector.close()
    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()