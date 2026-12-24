"""
简历解析工具：把 PDF / Word 简历转成纯文本，喂给画像生成 Skill。

支持：
- .pdf   → pdfplumber（纯 Python，无 C 扩展依赖，不被系统策略拦截）
- .docx  → python-docx
- .txt   → 直接读

用法：
    from tools.resume_parser import parse_resume
    text = parse_resume(path="D:/resume.pdf")

也可以作为 LangChain @tool 暴露（画像生成 Skill 调用）。
"""
import os
import tempfile


class ResumeParseError(Exception):
    """简历解析失败。"""


def _parse_pdf(path: str) -> str:
    try:
        import pdfplumber
    except ImportError as e:
        raise ResumeParseError(f"未安装 pdfplumber: {e}")

    parts = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ""
                if text.strip():
                    parts.append(text)
    except Exception as e:
        raise ResumeParseError(f"PDF 解析失败: {e}")

    text = "\n".join(parts).strip()
    if not text:
        raise ResumeParseError("PDF 文本为空（可能是扫描件）")
    return text


def _parse_docx(path: str) -> str:
    try:
        import docx
    except ImportError as e:
        raise ResumeParseError(f"未安装 python-docx: {e}")

    try:
        d = docx.Document(path)
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        # 也抓表格里的文字
        for table in d.tables:
            for row in table.rows:
                for cell in row.cells:
                    t = cell.text.strip()
                    if t:
                        parts.append(t)
    except Exception as e:
        raise ResumeParseError(f"Word 解析失败: {e}")

    text = "\n".join(parts).strip()
    if not text:
        raise ResumeParseError("DOCX 文本为空")
    return text


def _parse_txt(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read().strip()
    except Exception as e:
        raise ResumeParseError(f"文本读取失败: {e}")
    if not text:
        raise ResumeParseError("简历内容为空")
    return text


def parse_resume(path: str) -> str:
    """根据扩展名分派解析器，返回纯文本。"""
    if not os.path.exists(path):
        raise ResumeParseError(f"文件不存在: {path}")

    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return _parse_pdf(path)
    elif ext in (".docx", ".doc"):
        return _parse_docx(path)
    elif ext in (".txt", ".md"):
        return _parse_txt(path)
    else:
        raise ResumeParseError(f"不支持的文件类型: {ext}")


def parse_resume_bytes(filename: str, data: bytes) -> str:
    """FastAPI 上传文件走这里：先落临时文件，再解析。"""
    ext = os.path.splitext(filename)[1].lower()
    if ext not in (".pdf", ".docx", ".doc", ".txt", ".md"):
        raise ResumeParseError(f"不支持的文件类型: {ext}（请上传 PDF / Word / TXT）")

    suffix = ext or ".bin"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        return parse_resume(tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


# 自测试：python -m tools.resume_parser <某个简历路径>
if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法: python -m tools.resume_parser <简历路径>")
        sys.exit(1)
    try:
        text = parse_resume(sys.argv[1])
        print(f"解析成功，长度 {len(text)} 字符，前 500 字：\n")
        print(text[:500])
    except ResumeParseError as e:
        print(f"解析失败: {e}")
        sys.exit(2)
