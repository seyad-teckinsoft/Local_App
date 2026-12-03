from pathlib import Path
from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QSyntaxHighlighter
from PySide6.QtWidgets import QPlainTextEdit


TEXT_EXTENSIONS = {
    ".txt", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp",
    ".py", ".pyw", ".sh", ".bash", ".zsh",
    ".xml", ".json", ".yaml", ".yml",
    ".ini", ".cfg", ".conf", ".config",
    ".md", ".rst", ".log",
    ".bb", ".bbappend", ".inc",
    ".dts", ".dtsi", ".overlay",
    ".service", ".socket", ".target",
    ".cmake", ".mk",
    ".html", ".htm", ".css", ".js", ".ts",
    ".qrc", ".ui", ".pro", ".pri",
    ".csv", ".sql", ".toml",
}


def is_text_file(path):
    suffix = Path(path).suffix.lower()
    name = Path(path).name.lower()

    if suffix in TEXT_EXTENSIONS:
        return True

    if name in {
        "makefile", "dockerfile", "jenkinsfile",
        "readme", "license"
    }:
        return True

    try:
        with open(path, "rb") as f:
            sample = f.read(4096)
        return b"\x00" not in sample
    except OSError:
        return False


class CodeHighlighter(QSyntaxHighlighter):
    def __init__(self, document, extension, dark=False):
        super().__init__(document)
        self.extension = extension.lower().lstrip(".")
        self.dark = dark

        keyword = QTextCharFormat()
        keyword.setForeground(QColor("#569CD6" if dark else "#005CC5"))
        keyword.setFontWeight(QFont.Weight.Bold)

        string = QTextCharFormat()
        string.setForeground(QColor("#CE9178" if dark else "#A31515"))

        comment = QTextCharFormat()
        comment.setForeground(QColor("#6A9955" if dark else "#008000"))

        number = QTextCharFormat()
        number.setForeground(QColor("#B5CEA8" if dark else "#098658"))

        type_fmt = QTextCharFormat()
        type_fmt.setForeground(QColor("#4EC9B0" if dark else "#267F99"))

        self.rules = [
            (
                QRegularExpression(
                    r"\b(class|def|return|if|else|elif|for|while|in|"
                    r"import|from|as|try|except|finally|with|lambda|"
                    r"yield|pass|break|continue|static|const|volatile|"
                    r"struct|typedef|enum|sizeof|switch|case|default|"
                    r"do|goto|namespace|using|public|private|protected|"
                    r"virtual|override|template|new|delete|this|true|"
                    r"false|nullptr|None|True|False|and|or|not|is)\b"
                ),
                keyword,
            ),
            (
                QRegularExpression(r'"([^"\\]|\\.)*"|\'([^\'\\]|\\.)*\''),
                string,
            ),
            (
                QRegularExpression(r"\b(0x[0-9A-Fa-f]+|\d+(\.\d+)?)\b"),
                number,
            ),
            (
                QRegularExpression(
                    r"\b(void|int|char|short|long|float|double|bool|"
                    r"uint8_t|uint16_t|uint32_t|uint64_t|size_t|"
                    r"QString|QWidget|QObject|auto|str|list|dict|tuple)\b"
                ),
                type_fmt,
            ),
        ]

        if self.extension in {
            "c", "h", "cpp", "hpp", "cc", "cxx",
            "dts", "dtsi", "js", "ts"
        }:
            self.comment_patterns = [QRegularExpression(r"//.*$")]
        elif self.extension in {
            "py", "sh", "bash", "zsh", "yaml", "yml",
            "ini", "conf", "cfg", "toml", "bb", "bbappend"
        }:
            self.comment_patterns = [QRegularExpression(r"#.*$")]
        elif self.extension in {"xml", "html", "htm", "qrc", "ui"}:
            self.comment_patterns = [QRegularExpression(r"<!--.*-->")]
        else:
            self.comment_patterns = []

    def highlightBlock(self, text):
        for pattern, fmt in self.rules:
            match = pattern.match(text)
            while match.hasMatch():
                self.setFormat(
                    match.capturedStart(),
                    match.capturedLength(),
                    fmt,
                )
                start = match.capturedStart() + max(match.capturedLength(), 1)
                match = pattern.match(text, start)

        for pattern in self.comment_patterns:
            match = pattern.match(text)
            while match.hasMatch():
                self.setFormat(
                    match.capturedStart(),
                    match.capturedLength(),
                    comment_format(self.dark)
                )
                start = match.capturedStart() + max(match.capturedLength(), 1)
                match = pattern.match(text, start)


def comment_format(dark=False):
    fmt = QTextCharFormat()
    fmt.setForeground(QColor("#6A9955" if dark else "#008000"))
    return fmt


class Editor(QPlainTextEdit):
    def __init__(self, path=None, parent=None):
        super().__init__(parent)
        self.file_path = path or ""
        self.dark = False

        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFont("Consolas", 10))
        self.setTabStopDistance(
            4 * self.fontMetrics().horizontalAdvance(" ")
        )

        self.highlighter = None

    def load(self, path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            self.setPlainText(f.read())

        self.file_path = path
        self.document().setModified(False)
        self._create_highlighter()

    def save(self, path=None):
        path = path or self.file_path

        if not path:
            return False

        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(self.toPlainText())

        self.file_path = path
        self.document().setModified(False)
        self._create_highlighter()
        return True

    def _create_highlighter(self):
        if self.highlighter:
            self.highlighter.setDocument(None)

        extension = Path(self.file_path).suffix
        self.highlighter = CodeHighlighter(
            self.document(),
            extension,
            self.dark,
        )

    def apply_theme(self, dark):
        self.dark = dark
        if self.highlighter:
            self._create_highlighter()
