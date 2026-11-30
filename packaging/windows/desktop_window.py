import ctypes
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox


class WorkspacePage(QWebEnginePage):
    def __init__(self, workspace_url, profile, parent):
        super().__init__(profile, parent)
        self.workspace_url = workspace_url
        self.newWindowRequested.connect(self.open_link)

    def is_workspace(self, url):
        return (url.scheme(), url.host(), url.port()) == (
            self.workspace_url.scheme(), self.workspace_url.host(), self.workspace_url.port()
        )

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        if self.is_workspace(url) or not is_main_frame:
            return True
        if navigation_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            self.open_external(url)
        return False

    def open_link(self, request):
        if request.isUserInitiated():
            url = request.requestedUrl()
            if self.is_workspace(url):
                self.load(url)
            else:
                self.open_external(url)

    @staticmethod
    def open_external(url):
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)


def save_download(window, download):
    default = Path(download.downloadDirectory()) / download.downloadFileName()
    selected, _ = QFileDialog.getSaveFileName(window, "保存评测文件", str(default))
    if not selected:
        download.cancel()
        return
    destination = Path(selected)
    download.setDownloadDirectory(str(destination.parent))
    download.setDownloadFileName(destination.name)

    def report_failure(state):
        if state == QWebEngineDownloadRequest.DownloadState.DownloadInterrupted:
            QMessageBox.warning(window, "保存失败", download.interruptReasonString())

    download.stateChanged.connect(report_failure)
    download.accept()


def open_window(url, icon_path, backend):
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Apoxi0117.AIEvalLab.Desktop")
    app = QApplication(["AI Eval Lab"])
    app.setApplicationName("AI Eval Lab")
    app.setWindowIcon(QIcon(str(icon_path)))
    window = QMainWindow()
    window.setWindowTitle("AI Eval Lab")
    window.resize(1260, 820)

    view = QWebEngineView(window)
    profile = QWebEngineProfile.defaultProfile()
    profile.setHttpAcceptLanguage("zh-CN,zh;q=0.9,en;q=0.5")
    profile.downloadRequested.connect(lambda request: save_download(window, request))
    workspace_url = QUrl(url)
    page = WorkspacePage(workspace_url, profile, view)
    view.setPage(page)
    window.setCentralWidget(view)
    window.show()
    view.load(workspace_url)

    def check_backend():
        if backend.poll() is not None:
            watch.stop()
            QMessageBox.critical(window, "AI Eval Lab", "本地评测服务已停止。请关闭后重新打开软件。")
            window.close()

    watch = QTimer(window)
    watch.timeout.connect(check_backend)
    watch.start(1000)
    return app.exec()
