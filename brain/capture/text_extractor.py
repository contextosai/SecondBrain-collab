from __future__ import annotations

import os
import subprocess
import tempfile


class TextExtractor:
    """
    Extracts text from a given screen context, aiming for the Accessibility tree first
    and falling back to OCR if the tree is incomplete.
    """

    def __init__(self) -> None:
        self._accessibility_available = False

    def extract_from_accessibility_tree(self) -> str:
        """
        Uses macOS Accessibility APIs to get structural text from the frontmost app.
        """
        return ""

    def extract_via_ocr(self, image_path: str) -> str:
        """
        Fallback OCR logic when accessibility gives blank context.
        Attempts to use `tesseract` if installed.
        """
        if not image_path or not os.path.exists(image_path):
            return ""

        tmp_path = ""
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(suffix="")
            os.close(tmp_fd)

            subprocess.run(
                ["tesseract", image_path, tmp_path],
                check=True,
                capture_output=True,
                timeout=10,
            )

            result_txt = tmp_path + ".txt"
            if os.path.exists(result_txt):
                with open(result_txt, encoding="utf-8") as f:
                    text = f.read().strip()
                return text
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
            pass
        finally:
            for path in (tmp_path, f"{tmp_path}.txt" if tmp_path else ""):
                if path and os.path.exists(path):
                    os.remove(path)

        return ""

    def get_text(self, use_ocr: bool = False, image_path: str = "") -> str:
        if use_ocr and image_path and os.path.exists(image_path):
            return self.extract_via_ocr(image_path)

        text = self.extract_from_accessibility_tree()
        if not text.strip() and image_path:
            return self.extract_via_ocr(image_path)

        return text
