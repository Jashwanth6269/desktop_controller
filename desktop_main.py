"""Control the desktop pointer with fingertip motion and deliberate pinches."""

import math
import time

import cv2
import pyautogui

from config import CONFIDENCE_THRESHOLD, WINDOW_NAME
from hand_tracker import HandTracker
from keyboard_controller import KeyboardController


# Map only the middle 80% of the webcam image to the screen. This avoids
# requiring the hand to reach the camera frame edges to reach screen corners.
ACTIVE_MIN, ACTIVE_MAX = 0.10, 0.90
PINCH_ON = {"index": 0.52, "pinky": 0.52, "middle": 0.46}
PINCH_OFF = {"index": 0.68, "pinky": 0.68, "middle": 0.64}
SCROLL_STEP = 0.012


def distance(a, b, vertical_scale=1.0):
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * vertical_scale)


class PinchClickDetector:
    """Emit one click when a stable pinch closes; re-arm when fingers open."""

    def __init__(self):
        self.active = None
        self.candidate = None
        self.close_frames = 0
        self.open_frames = 0
        self.cursor_frozen = False

    def reset(self):
        self.active = None
        self.candidate = None
        self.close_frames = self.open_frames = 0
        self.cursor_frozen = False

    def update(self, points, now, vertical_scale=1.0):
        palm_width = points.get("palm_width", 0.0)
        thumb = points.get("thumb")
        self.cursor_frozen = False
        if not palm_width or thumb is None:
            self.reset()
            return None

        ratios = {
            finger: distance(thumb, points[finger], vertical_scale) / palm_width
            for finger in ("index", "middle", "pinky")
        }
        # Freeze before the pinch closes fully, while the tracked index tip is
        # curling away from the target. Keep it frozen through the click frame.
        self.cursor_frozen = (
            self.active is not None
            or ratios["index"] < 0.62
            or ratios["middle"] < 0.55
            or ratios["pinky"] < 0.62
        )
        if self.active is None:
            closed = [finger for finger, ratio in ratios.items()
                      if ratio < PINCH_ON[finger]]
            candidate = min(closed, key=lambda finger: ratios[finger]) if closed else None
            if candidate:
                self.close_frames = self.close_frames + 1 if candidate == self.candidate else 1
                self.candidate = candidate
                if self.close_frames >= 2:
                    self.active = candidate
                    self.open_frames = 0
                    return "right" if candidate == "middle" else "left"
            else:
                self.close_frames = 0
                self.candidate = None
            return None

        if ratios[self.active] > PINCH_OFF[self.active]:
            self.open_frames += 1
            if self.open_frames >= 2:
                action = self.active
                self.active = None
                self.candidate = None
                self.close_frames = self.open_frames = 0
                self.cursor_frozen = True
                return action
        else:
            self.open_frames = 0
        return None


def map_axis(value, screen_size):
    value = (value - ACTIVE_MIN) / (ACTIVE_MAX - ACTIVE_MIN)
    value = max(0.0, min(1.0, value))
    # Keep PyAutoGUI's corner failsafe reachable without moving onto a corner.
    margin = min(8, max(1, screen_size // 100))
    return margin + int(value * (screen_size - 1 - 2 * margin))


def main():
    tracker = controller = None
    try:
        tracker = HandTracker()
        controller = KeyboardController()
        # Desktop mode should control the pointer as soon as the preview starts.
        # Ctrl+Alt+G remains available to pause and resume it.
        controller.enabled = True
        screen_width, screen_height = pyautogui.size()
        cursor_x = cursor_y = None
        pinch_detector = PinchClickDetector()
        scroll_anchor_y = None
        last_action = "Move index finger to move pointer"
        action_until = 0.0
        previous_frame = time.monotonic()
        fps = 0.0
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)

        while not controller.stopped.is_set():
            frame, index_tip, confidence = tracker.read()
            if frame is None:
                print("Webcam frame could not be read; stopping controller.")
                break

            now = time.monotonic()
            dt = max(now - previous_frame, 1e-6)
            fps = 0.9 * fps + 0.1 / dt if fps else 1.0 / dt
            previous_frame = now
            if controller.consume_toggle():
                print(f"Desktop control {'enabled' if controller.enabled else 'paused'}.")
                pinch_detector.reset()

            points = tracker.last_points
            status = "NO HAND"
            if index_tip and confidence >= CONFIDENCE_THRESHOLD:
                status = "TRACKING"
                scroll_mode = points.get("scroll_mode", False)
                click = None
                vertical_scale = frame.shape[0] / frame.shape[1]
                if controller.enabled and not scroll_mode:
                    click = pinch_detector.update(points, now, vertical_scale)
                else:
                    pinch_detector.reset()

                # During a pinch the index tip curls and would otherwise drag
                # the cursor off the control being clicked. Keep both the real
                # and smoothed cursor fixed until the click is complete.
                if not pinch_detector.cursor_frozen or cursor_x is None:
                    target_x = map_axis(index_tip[0], screen_width)
                    target_y = map_axis(index_tip[1], screen_height)
                    if cursor_x is None:
                        cursor_x, cursor_y = target_x, target_y
                    else:
                        dx, dy = target_x - cursor_x, target_y - cursor_y
                        if abs(dx) > 1.5:
                            cursor_x += (0.50 if abs(dx) > 70 else 0.28) * dx
                        if abs(dy) > 1.5:
                            cursor_y += (0.50 if abs(dy) > 70 else 0.28) * dy

                if controller.enabled:
                    if scroll_mode:
                        pyautogui.moveTo(int(cursor_x), int(cursor_y), duration=0)
                        hand_center = points.get("hand_center", index_tip)
                        if scroll_anchor_y is None:
                            scroll_anchor_y = hand_center[1]
                        movement = scroll_anchor_y - hand_center[1]
                        if abs(movement) >= SCROLL_STEP:
                            ticks = max(-4, min(4, int(movement / SCROLL_STEP)))
                            if ticks:
                                pyautogui.scroll(ticks)
                                scroll_anchor_y -= ticks * SCROLL_STEP
                                last_action = "SCROLL UP" if ticks > 0 else "SCROLL DOWN"
                                action_until = now + 1.0
                    else:
                        scroll_anchor_y = None
                        if not pinch_detector.cursor_frozen:
                            pyautogui.moveTo(int(cursor_x), int(cursor_y), duration=0)
                        if click:
                            button = "left" if click == "left" else "right"
                            pyautogui.click(button=button)
                            last_action = f"{button.upper()} CLICK"
                            action_until = now + 1.0
                            print(f"Desktop action: {last_action.lower()}")
                else:
                    pinch_detector.reset()
                    scroll_anchor_y = None
            else:
                # Require a fresh pinch after the hand leaves and returns.
                pinch_detector.reset()
                scroll_anchor_y = None

            cv2.putText(frame, f"Hand: {status}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                        0.65, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.putText(frame, f"Action: {last_action if now < action_until else 'MOVE POINTER'}",
                        (12, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.putText(frame, f"FPS: {fps:.0f}", (12, 84), cv2.FONT_HERSHEY_SIMPLEX,
                        0.60, (255, 255, 255), 2, cv2.LINE_AA)
            control_text = "CONTROL: ON" if controller.enabled else "CONTROL: OFF"
            color = (50, 230, 50) if controller.enabled else (0, 180, 255)
            cv2.putText(frame, control_text + " (Ctrl+Alt+G)", (12, 112),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.60, color, 2, cv2.LINE_AA)
            cv2.putText(frame, "Thumb+index or pinky=LEFT | thumb+middle=RIGHT",
                        (12, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(frame, "Hold pinch briefly; separate fingers before next click", (12, 164),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(frame, "Index+middle straight, move hand vertically to scroll", (12, 188),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(frame, "Ctrl+Alt+G=toggle | Esc=quit", (12, 212),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow(WINDOW_NAME, frame)
            cv2.waitKey(1)
    except KeyboardInterrupt:
        pass
    finally:
        if controller is not None:
            controller.close()
        if tracker is not None:
            tracker.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
