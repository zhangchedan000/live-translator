"""程序入口。"""

from __future__ import annotations

import os
import sys
import traceback


def selftest(report_path: str) -> int:
    """打包后的自检：确认界面和声卡组件都能正常加载。构建流程会调用它。"""
    if sys.platform != "win32":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    lines: list[str] = []
    code = 0
    try:
        from PySide6.QtWidgets import QApplication

        from live_translator import VERSION, audio, protocol, theme
        from live_translator.ui import MainWindow

        app = QApplication(sys.argv[:1])
        theme.apply(app)
        window = MainWindow()
        window.show()
        app.processEvents()
        inputs, outputs = audio.list_devices()
        lines.append(f"version={VERSION}")
        lines.append(f"sounddevice_loaded={audio.sd is not None} {audio.SD_ERROR}")
        lines.append(f"inputs={len(inputs)} outputs={len(outputs)}")
        lines.append(f"tabs={window.tabs.count()}")
        if app.windowIcon().isNull():
            raise RuntimeError("软件图标没有打包进来")
        lines.append("url=" + protocol.build_url({"workspace_id": "ws", "region": "singapore", "model": "m"}))
        # 弹幕组件：确认打包后也能加载
        import httpx
        from TikTokLive import TikTokLiveClient
        from TikTokLive.client import errors as tiktok_errors
        from TikTokLive.events import CommentEvent, FollowEvent, GiftEvent

        import azure.cognitiveservices.speech as azure_speech

        azure_speech.audio.PushAudioInputStream(
            stream_format=azure_speech.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        ).close()  # 真的调一次，确认微软语音组件的动态库也打包进来了
        lines.append(f"azure_speech_loaded=True {azure_speech.__version__}")
        TikTokLiveClient(unique_id="selftest")
        lines.append(f"tiktoklive_loaded=True httpx={httpx.__version__}")
        if audio.sd is None:
            code = 2
        window.close()
    except Exception:
        lines.append(traceback.format_exc())
        code = 1
    lines.append(f"exit={code}")
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return code


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        return selftest(sys.argv[2])

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv)
    try:
        from live_translator import theme
        from live_translator.ui import MainWindow

        theme.apply(app)

        window = MainWindow()
    except Exception:
        QMessageBox.critical(None, "直播同传", "启动失败：\n" + traceback.format_exc())
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
