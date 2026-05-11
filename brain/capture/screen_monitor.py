import datetime
import time

from brain.models.capture import ScreenEvent
from brain.storage.context_db import ContextDB


def _utcnow_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class ScreenMonitor:
    def __init__(self, db: ContextDB):
        self.db = db
        self.running = False

    def start(self):
        self.running = True
        print("Starting Screen Monitor daemon...")
        self._run_loop()

    def stop(self):
        self.running = False

    def _run_loop(self):
        while self.running:
            event = self.capture_current_context()
            if event:
                self.db.insert_screen_event(event)

            # Polling every 5 seconds instead of pure event-driven
            # to avoid hanging the daemon on accessibility permission prompts.
            time.sleep(5)

    def capture_current_context(self) -> ScreenEvent:
        """
        Takes a screenshot, extracts accessibility properties, or falls back to OCR.
        """
        import os
        import subprocess
        import tempfile

        from brain.capture.text_extractor import TextExtractor

        # 1. Get active App Name via JXA (Doesn't trigger Accessibility prompts)
        app_name = "Unknown App"
        jxa_script = "ObjC.import('AppKit'); $.NSWorkspace.sharedWorkspace.frontmostApplication.localizedName.js;"  # noqa: E501
        try:
            result = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", jxa_script],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if result.returncode == 0:
                app_name = result.stdout.strip()
        except subprocess.TimeoutExpired:
            pass

        # 2. Take physical screenshot to temp dir
        tmp_dir = tempfile.gettempdir()
        timestamp_str = _utcnow_naive().strftime("%Y%m%d%H%M%S")
        img_path = os.path.join(tmp_dir, f"context_capture_{timestamp_str}.png")

        try:
            subprocess.run(["screencapture", "-x", "-C", img_path], check=False, timeout=5)
        except Exception as e:
            print(f"Failed to capture screen: {e}")
            img_path = None

        # 3. Extract text
        extractor = TextExtractor()
        extracted_text = extractor.get_text(use_ocr=True, image_path=img_path)

        return ScreenEvent(
            timestamp=_utcnow_naive(),
            window_title="Unknown Window",  # Omitting until Accessibility permissions are robust
            app_name=app_name,
            extracted_text=extracted_text,
            image_path=img_path,
            is_ocr_fallback=True,
        )


if __name__ == "__main__":
    db = ContextDB()
    m = ScreenMonitor(db)
    m.start()
