"""MinerU parser 层单元测试。

覆盖：
- `_security.validate_upload`：MIME 白名单 / 大小上限 / 文件名净化
- `_paths.validate_*` / `safe_resolve`：路径遍历防御
- `_zip.extract_content_list` / `enumerate_images` / `sha_from_image_path`
- `adapter.adapt`：章节切分 + seq + table_title / image_title 提取
- `adapter.truncate_tables_json` / `truncate_images_json`
- `client._build_form`：字段名与类型
- `service._parse_tables_json` / `_parse_images_json`

全部纯函数 / 无外部依赖（无 Milvus / Redis / MinerU）。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi import HTTPException


# ==========================================
# _security.validate_upload
# ==========================================
class TestValidateUpload:
    def test_valid_pdf_returns_purified_filename(self):
        from app.agent.rag.parser._security import validate_upload

        result = validate_upload(
            filename="report.pdf",
            content=b"%PDF-1.4 hello",
            mime="application/pdf",
        )
        assert result == "report.pdf"

    def test_strips_path_separators_from_filename(self):
        from app.agent.rag.parser._security import validate_upload

        # Windows 与 POSIX 路径分隔符都该被 basename 去掉
        result = validate_upload(
            filename="../../etc/passwd",
            content=b"%PDF-1.4",
            mime="application/pdf",
        )
        assert "/" not in result
        assert ".." not in result

    def test_strips_control_chars(self):
        from app.agent.rag.parser._security import validate_upload

        result = validate_upload(
            filename="bad\x00name.pdf",
            content=b"%PDF-1.4",
            mime="application/pdf",
        )
        assert "\x00" not in result
        assert result == "badname.pdf"

    def test_rejects_empty_filename_after_purification(self):
        from app.agent.rag.parser._security import validate_upload

        with pytest.raises(HTTPException) as exc:
            validate_upload(filename="///", content=b"%PDF-1.4", mime="application/pdf")
        assert exc.value.status_code == 400

    def test_rejects_oversized_upload_with_413(self):
        from app.agent.rag.parser._security import validate_upload
        from app.core.config import settings

        too_big = b"x" * (settings.mineru_max_upload_bytes + 1)
        with pytest.raises(HTTPException) as exc:
            validate_upload(
                filename="big.pdf", content=too_big, mime="application/pdf"
            )
        assert exc.value.status_code == 413

    def test_rejects_unsupported_mime_with_415(self):
        from app.agent.rag.parser._security import validate_upload

        with pytest.raises(HTTPException) as exc:
            validate_upload(
                filename="readme.txt",
                content=b"hello",
                mime="text/plain",
            )
        assert exc.value.status_code == 415

    @pytest.mark.parametrize(
        "mime",
        [
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ],
    )
    def test_all_whitelisted_mimes_accepted(self, mime):
        from app.agent.rag.parser._security import validate_upload

        result = validate_upload(filename="x.bin", content=b"ok", mime=mime)
        assert result == "x.bin"

    def test_filename_truncation_keeps_extension(self):
        from app.agent.rag.parser._security import validate_upload

        long_name = "a" * 300 + ".pdf"
        result = validate_upload(
            filename=long_name, content=b"%PDF-1.4", mime="application/pdf"
        )
        assert len(result) <= 200
        assert result.endswith(".pdf")


# ==========================================
# _paths
# ==========================================
class TestPaths:
    def test_validate_document_id_accepts_non_negative(self):
        from app.agent.rag.parser._paths import validate_document_id

        assert validate_document_id(0) == 0
        assert validate_document_id(123) == 123

    @pytest.mark.parametrize("bad", [-1, -999, 2**63, "123", None, 1.5])
    def test_validate_document_id_rejects_invalid(self, bad):
        from app.agent.rag.parser._paths import validate_document_id

        with pytest.raises(ValueError):
            validate_document_id(bad)  # type: ignore[arg-type]

    def test_validate_image_sha_accepts_hex(self):
        from app.agent.rag.parser._paths import validate_image_sha

        assert validate_image_sha("abc123def456") == "abc123def456"
        assert validate_image_sha("A-B_C") == "A-B_C"

    @pytest.mark.parametrize("bad", ["../etc", "a/b", "a\\b", "", "x" * 200, None])
    def test_validate_image_sha_rejects_traversal(self, bad):
        from app.agent.rag.parser._paths import validate_image_sha

        with pytest.raises(ValueError):
            validate_image_sha(bad)  # type: ignore[arg-type]

    def test_safe_resolve_rejects_dotdot(self, tmp_path):
        from app.agent.rag.parser._paths import safe_resolve

        with pytest.raises(ValueError):
            safe_resolve(tmp_path, 1, "..", "..", "etc", "passwd")

    def test_safe_resolve_accepts_legitimate_path(self, tmp_path):
        from app.agent.rag.parser._paths import safe_resolve

        target = safe_resolve(tmp_path, 1, "images", "abc.jpg")
        assert str(target).startswith(str(tmp_path.resolve()))


# ==========================================
# _zip
# ==========================================
def _build_mineru_zip(
    *,
    content_list: list[dict] | None = None,
    images: dict[str, bytes] | None = None,
    stem: str = "doc",
) -> bytes:
    """构造 MinerU 风格 ZIP（content_list.json + images/）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{stem}_content_list.json", json.dumps(content_list or [], ensure_ascii=False))
        for sha, blob in (images or {}).items():
            zf.writestr(f"images/{sha}.jpg", blob)
    return buf.getvalue()


class TestZip:
    def test_extract_content_list_parses_json(self):
        from app.agent.rag.parser._zip import extract_content_list

        zip_bytes = _build_mineru_zip(
            content_list=[{"type": "text", "text": "hello"}]
        )
        blocks = extract_content_list(zip_bytes)
        assert len(blocks) == 1
        assert blocks[0].type == "text"
        assert blocks[0].text == "hello"

    def test_extract_content_list_raises_when_missing(self):
        from app.agent.rag.parser._zip import extract_content_list

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("other.json", "[]")
        with pytest.raises(ValueError):
            extract_content_list(buf.getvalue())

    def test_extract_content_list_skips_malformed_blocks(self):
        """v11：单块脏数据（如 list_items 含 null 触发 ValidationError）只跳过该块，
        不炸整篇文档解析；其余块正常返回。"""
        from app.agent.rag.parser._zip import extract_content_list

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "正常块"},
                {"type": "list", "list_items": ["ok", None]},  # null 元素 → list[str] 校验失败
                {"type": "text", "text": "另一正常块"},
            ]
        )
        blocks = extract_content_list(zip_bytes)
        assert [b.type for b in blocks] == ["text", "text"]
        assert blocks[0].text == "正常块"

    def test_enumerate_images_returns_sha_to_bytes(self):
        from app.agent.rag.parser._zip import enumerate_images

        zip_bytes = _build_mineru_zip(
            images={"abc123": b"img1", "def456": b"img2"}
        )
        result = enumerate_images(zip_bytes)
        assert result == {"abc123": b"img1", "def456": b"img2"}

    def test_enumerate_images_empty_when_no_images_dir(self):
        from app.agent.rag.parser._zip import enumerate_images

        zip_bytes = _build_mineru_zip(content_list=[])
        assert enumerate_images(zip_bytes) == {}

    @pytest.mark.parametrize(
        "path,expected",
        [
            ("images/abc.jpg", "abc"),
            ("images/def.png", "def"),
            ("images/ghi", "ghi"),
            # MinerU pipeline 新版 / vlm backend 的 img_path 可能带 stem/xxx/ 前缀，
            # sha_from_image_path 取最后一段做 stem，前缀无关
            ("stem/auto/images/abc.jpg", "abc"),
            ("stem/vlm/images/def.png", "def"),
            ("", None),
            (None, None),
        ],
    )
    def test_sha_from_image_path(self, path, expected):
        from app.agent.rag.parser._zip import sha_from_image_path

        assert sha_from_image_path(path) == expected

    def test_enumerate_images_finds_files_in_flat_images_dir(self):
        """向后兼容：扁平 `images/{sha}.jpg` 布局仍能匹配。"""
        from app.agent.rag.parser._zip import enumerate_images

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc_content_list.json", "[]")
            zf.writestr("images/abc.jpg", b"img1")
            zf.writestr("images/def.png", b"img2")
        result = enumerate_images(buf.getvalue())
        assert result == {"abc": b"img1", "def": b"img2"}

    @pytest.mark.parametrize(
        "prefix",
        [
            "doc/auto",      # pipeline 新版
            "doc/vlm",       # vlm backend（未来）
            "doc/hybrid",    # hybrid backend（未来）
            "了解内容与本月计划/auto",  # 用户实际场景（含中文 stem）
        ],
    )
    def test_enumerate_images_finds_files_in_nested_images_dir(self, prefix):
        """v10.1：MinerU 把图片放在 `{stem}/{backend}/images/{sha}.jpg`，
        enumerate_images 应识别路径倒数第二段为 `images` 的文件。"""
        from app.agent.rag.parser._zip import enumerate_images

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{prefix}/content_list.json", "[]")
            zf.writestr(
                f"{prefix}/images/0fa502109917eeb9cbc454d3062940ad815731507ca8221c036c796a365a0e5b.jpg",
                b"img-bytes",
            )
        result = enumerate_images(buf.getvalue())
        assert result == {
            "0fa502109917eeb9cbc454d3062940ad815731507ca8221c036c796a365a0e5b": b"img-bytes"
        }

    def test_enumerate_images_ignores_files_not_directly_under_images_dir(self):
        """images 子目录下的文件应被忽略（只取 images/{sha}.jpg，不取 images/sub/xxx）。"""
        from app.agent.rag.parser._zip import enumerate_images

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc/images/abc.jpg", b"keep")
            zf.writestr("doc/images/sub/deep.jpg", b"skip")  # parts[-2]='sub'
            zf.writestr("doc/markdown/notes.md", b"skip")    # parts[-2]='markdown'
        result = enumerate_images(buf.getvalue())
        assert result == {"abc": b"keep"}


# ==========================================
# adapter.adapt
# ==========================================
class TestAdapt:
    def test_single_text_block_produces_one_chapter(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[{"type": "text", "text": "hello world"}]
        )
        result = adapt(zip_bytes, "测试文档")
        assert result.document_title == "测试文档"
        assert len(result.chapters) == 1
        assert result.chapters[0].chapter_id == 0
        assert result.chapters[0].chapter_title == "测试文档"
        assert result.chapters[0].paragraphs == ["hello world"]

    def test_text_level_1_starts_new_chapter(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "前言内容"},
                {"type": "text", "text": "第一章 标题", "text_level": 1},
                {"type": "text", "text": "第一章正文"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert len(result.chapters) == 2
        assert result.chapters[0].paragraphs == ["前言内容"]
        assert result.chapters[1].chapter_title == "第一章 标题"
        assert result.chapters[1].paragraphs == ["第一章正文"]
        # v10：chapter_id = 切点在 content_list 的实际下标（H1 块在 idx=1）
        assert result.chapters[1].chapter_id == 1

    def test_text_level_2_also_starts_new_chapter(self):
        """v10：H2（text_level=2）也切成独立 chapter。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "前言内容"},
                {"type": "text", "text": "二级标题", "text_level": 2},
                {"type": "text", "text": "二级正文"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert len(result.chapters) == 2
        assert result.chapters[0].paragraphs == ["前言内容"]
        assert result.chapters[1].chapter_title == "二级标题"
        assert result.chapters[1].paragraphs == ["二级正文"]
        # H2 块在 idx=1
        assert result.chapters[1].chapter_id == 1

    def test_h1_and_h2_produce_flat_chapter_list(self):
        """v10：H1 和 H2 都切章，扁平结构不保留层级。

        v10.1：preface（chapter_title=文档名）被保留作为第 0 个 chapter，
        之后是 H1/H2 触发的实际章节。
        """
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "一级标题", "text_level": 1},  # idx=0
                {"type": "text", "text": "一级正文"},                    # idx=1
                {"type": "text", "text": "二级标题A", "text_level": 2},  # idx=2
                {"type": "text", "text": "二级正文A"},                   # idx=3
                {"type": "text", "text": "二级标题B", "text_level": 2},  # idx=4
                {"type": "text", "text": "二级正文B"},                   # idx=5
            ]
        )
        result = adapt(zip_bytes, "doc")
        # preface + H1 + 2 个 H2 = 4 个 chapter
        assert len(result.chapters) == 4
        titles = [c.chapter_title for c in result.chapters]
        assert titles == ["doc", "一级标题", "二级标题A", "二级标题B"]
        # 无父子层级关系（无 parent_chapter_id 字段）
        for c in result.chapters:
            assert not hasattr(c, "parent_chapter_id")

    def test_text_level_3_treated_as_paragraph(self):
        """v10：H3（text_level=3）不切章，文本进当前 chapter.paragraphs。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "一级标题", "text_level": 1},  # idx=0 → chapter@0
                {"type": "text", "text": "三级标题", "text_level": 3},  # idx=1 → 段落
                {"type": "text", "text": "正文"},                       # idx=2 → 段落
            ]
        )
        result = adapt(zip_bytes, "doc")
        # preface（空） + H1 chapter
        assert len(result.chapters) == 2
        # H3 文本和普通正文都进 H1 chapter 的 paragraphs
        ch = result.chapters[1]
        assert ch.paragraphs == ["三级标题", "正文"]

    def test_chapter_id_is_consecutive_heading_order(self):
        """v10.2：chapter_id = H1/H2 触发顺序的连号（1, 2, 3, ...），preface 固定 0。

        构造 [H1, text, H2, text, H2, text]，期望 chapter_id 为 [0, 1, 2, 3]
        （preface + 3 个切点），不再依赖 content_list 下标。
        """
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "一级标题", "text_level": 1},
                {"type": "text", "text": "正文1"},
                {"type": "text", "text": "二级标题A", "text_level": 2},
                {"type": "text", "text": "正文2"},
                {"type": "text", "text": "二级标题B", "text_level": 2},
                {"type": "text", "text": "正文3"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        # preface@0 + 3 个切点连号
        assert [c.chapter_id for c in result.chapters] == [0, 1, 2, 3]
        # 升序 = 文档阅读顺序
        ids = [c.chapter_id for c in result.chapters]
        assert ids == sorted(ids)

    def test_seq_counter_resets_per_chapter_and_shared_across_blocks(self):
        """seq 是章节内序号，text/table/image 共享，每开新章节 reset 为 0。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "正文A"},          # seq=0
                {"type": "text", "text": "正文B"},          # seq=1
                {
                    "type": "table",
                    "table_body": "<table></table>",
                    "table_caption": ["表一 标题"],
                    "page_idx": 2,
                },                                          # seq=2
                {"type": "text", "text": "正文C"},          # seq=3
                {
                    "type": "image",
                    "img_path": "images/abc.jpg",
                    "image_caption": ["图一 标题"],
                    "page_idx": 3,
                },                                          # seq=4
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert len(result.chapters) == 1
        ch = result.chapters[0]
        # tables[0].seq=2，table_title 来自 caption[0]
        assert ch.tables[0].seq == 2
        assert ch.tables[0].table_title == "表一 标题"
        # images[0].seq=4，image_title 来自 caption[0]
        assert ch.images[0].seq == 4
        assert ch.images[0].image_title == "图一 标题"
        assert ch.images[0].image_sha == "abc"

    def test_caption_empty_yields_none_title(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "table", "table_body": "<table></table>"},  # 无 caption
                {"type": "image", "img_path": "images/x.jpg"},        # 无 caption
            ]
        )
        result = adapt(zip_bytes, "doc")
        ch = result.chapters[0]
        assert ch.tables[0].table_title is None
        assert ch.images[0].image_title is None

    def test_table_title_falls_back_to_footnote_when_caption_absent(self):
        """v10.1：caption 为空但 footnote 有值时，table_title 取 footnote[0]。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {
                    "type": "table",
                    "table_body": "<table></table>",
                    "table_footnote": ["表注里的标题"],
                },
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].tables[0].table_title == "表注里的标题"

    def test_image_title_falls_back_to_footnote_when_caption_absent(self):
        """v10.1：caption 为空但 footnote 有值时，image_title 取 footnote[0]。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {
                    "type": "image",
                    "img_path": "images/abc.jpg",
                    "image_footnote": ["图注里的标题"],
                },
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].images[0].image_title == "图注里的标题"

    def test_caption_takes_priority_over_footnote(self):
        """caption 和 footnote 都有值时，caption 优先。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {
                    "type": "table",
                    "table_body": "<table></table>",
                    "table_caption": ["来自 caption"],
                    "table_footnote": ["来自 footnote"],
                },
                {
                    "type": "image",
                    "img_path": "images/abc.jpg",
                    "image_caption": ["来自 caption"],
                    "image_footnote": ["来自 footnote"],
                },
            ]
        )
        result = adapt(zip_bytes, "doc")
        ch = result.chapters[0]
        assert ch.tables[0].table_title == "来自 caption"
        assert ch.images[0].image_title == "来自 caption"

    def test_empty_chapters_are_kept_as_preface(self):
        """v10.1：adapter 不再过滤空 chapter；preface（chapter_title=文档名）始终保留。

        构造 [H1, H2, text]：
        - 前言（chapter_id=0，chapter_title="doc"，空 paragraphs）→ 保留
        - H1 触发 chapter@0（chapter_title="一级标题"，空 paragraphs）→ 保留
        - H2 触发 chapter@1（chapter_title="二级标题"，含 text）→ 保留
        """
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "一级标题", "text_level": 1},
                {"type": "text", "text": "二级标题", "text_level": 2},
                {"type": "text", "text": "正文"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        # 3 个 chapter 都保留（含 2 个空 chapter）
        assert len(result.chapters) == 3
        assert [c.chapter_title for c in result.chapters] == [
            "doc", "一级标题", "二级标题",
        ]
        # 只有最后一个 chapter 有正文
        assert result.chapters[0].paragraphs == []
        assert result.chapters[1].paragraphs == []
        assert result.chapters[2].paragraphs == ["正文"]

    def test_document_id_is_crc32_stable(self):
        import zlib
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(content_list=[{"type": "text", "text": "x"}])
        r1 = adapt(zip_bytes, "same title")
        r2 = adapt(zip_bytes, "same title")
        assert r1.document_id == r2.document_id
        assert r1.document_id == zlib.crc32("same title".encode("utf-8"))

    def test_document_id_changes_with_title(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(content_list=[{"type": "text", "text": "x"}])
        a = adapt(zip_bytes, "title A")
        b = adapt(zip_bytes, "title B")
        assert a.document_id != b.document_id


class TestAdaptBlockTypes:
    """v11：MinerU 官方内容块类型补齐（list / equation / code / chart）+ 未处理类型可观测。"""

    def test_list_block_joins_items_into_single_paragraph(self):
        """list_items 成组 join 为单条 paragraph（含空白项过滤），不拆散列表语义。

        注：null 元素属脏数据，在 _zip 的 pydantic 校验层就被整块拦截（见 TestZip 容错用例）；
        这里只测合法 str 内的空串/空白过滤（adapter 层职责）。
        """
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "list", "list_items": ["1. 了解部署应用时的负载均衡；", "", "  ", "2. 优化数据库查询；"], "page_idx": 0},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == [
            "1. 了解部署应用时的负载均衡；\n2. 优化数据库查询；"
        ]

    def test_empty_list_block_skipped(self):
        """list_items 全空白（或字段缺失）时跳过，不产生空 paragraph。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "正文"},
                {"type": "list", "list_items": ["", " "]},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["正文"]

    def test_equation_block_latex_goes_to_paragraph(self):
        """equation 块的 LaTeX（text 字段，带 $ 定界）入 paragraph。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "equation", "text": "$\\nE = mc^2\\n$", "text_format": "latex", "page_idx": 0},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["$\\nE = mc^2\\n$"]

    def test_equation_block_without_text_falls_back_to_image(self):
        """text 缺失的异常 equation 块按 image 兜底（img_path 提 sha），防内容全丢。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "equation", "img_path": "images/eq123.jpg", "page_idx": 1},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].images[0].image_sha == "eq123"
        assert result.chapters[0].paragraphs == []

    def test_equation_block_fully_empty_skipped(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[{"type": "equation"}, {"type": "text", "text": "正文"}]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["正文"]

    def test_code_block_caption_and_fenced_body(self):
        """code 块：caption 先入 paragraph，code_body 包裸 ``` 围栏入 paragraph。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {
                    "type": "code",
                    "code_body": "def main():\n    pass",
                    "code_caption": ["代码 1 示例"],
                    "page_idx": 0,
                },
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == [
            "代码 1 示例",
            "```\ndef main():\n    pass\n```",
        ]

    def test_code_block_title_falls_back_to_footnote(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {
                    "type": "code",
                    "code_body": "print(1)",
                    "code_footnote": ["算法 1"],
                },
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["算法 1", "```\nprint(1)\n```"]

    def test_code_block_fully_empty_skipped(self):
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[{"type": "code"}, {"type": "text", "text": "正文"}]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["正文"]

    def test_chart_block_image_and_markdown_content(self):
        """chart 块（vlm 后端）：sha 进 images + caption/content 入 paragraphs，整块计 1 个 seq。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "引言"},               # seq=0
                {
                    "type": "chart",
                    "img_path": "images/c1.jpg",
                    "image_caption": ["图 1 销量趋势"],
                    "content": "|月份|销量|\n|---|---|\n|1月|10|",
                    "page_idx": 2,
                },                                                 # seq=1
                {"type": "text", "text": "结论"},                  # seq=2
            ]
        )
        result = adapt(zip_bytes, "doc")
        ch = result.chapters[0]
        assert ch.images[0].image_sha == "c1"
        assert ch.images[0].image_title == "图 1 销量趋势"
        assert ch.images[0].seq == 1
        assert ch.paragraphs == ["引言", "图 1 销量趋势", "|月份|销量|\n|---|---|\n|1月|10|", "结论"]

    def test_chart_block_without_img_keeps_markdown(self):
        """无 img_path 的 chart（异常）：content markdown 仍入正文。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "chart", "content": "|a|b|\n|---|---|\n|1|2|"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].images == []
        assert result.chapters[0].paragraphs == ["|a|b|\n|---|---|\n|1|2|"]

    def test_unhandled_types_counted_in_raw_meta(self):
        """未处理类型（含页面辅助块 header）不进正文，聚合计数进 raw_meta["ignored_types"]。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "正文"},
                {"type": "header", "text": "机密文件 第 1 页"},
                {"type": "header", "text": "机密文件 第 2 页"},
                {"type": "page_number", "text": "1"},
                {"type": "future_new_type", "text": "whatever"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert result.chapters[0].paragraphs == ["正文"]
        assert result.raw_meta["ignored_types"] == {
            "header": 2, "page_number": 1, "future_new_type": 1
        }

    def test_preface_content_preserved_in_chapter_zero(self):
        """v11 修复：第一个切点之前的前言正文保留在 chapter 0，不再被静默丢弃。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "本文档前言内容"},
                {"type": "text", "text": "第一章 标题", "text_level": 1},
                {"type": "text", "text": "第一章正文"},
            ]
        )
        result = adapt(zip_bytes, "doc")
        assert len(result.chapters) == 2
        assert result.chapters[0].chapter_id == 0
        assert result.chapters[0].chapter_title == "doc"
        assert result.chapters[0].paragraphs == ["本文档前言内容"]
        assert result.chapters[1].paragraphs == ["第一章 标题", "第一章正文"]


class TestMergeShortChapters:
    """adapter 短章合并功能（min_char_count 参数）。"""

    def test_merge_short_chapter_to_next(self):
        """短章合并到后继，标题「前 - 后」，char_count 累加，chapter_id 重排。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                # 长章 A：char_count 充足
                {"type": "text", "text": "长A", "text_level": 1},
                {"type": "text", "text": "x" * 50},
                # 短章 B：仅标题
                {"type": "text", "text": "短B", "text_level": 1},
                # 长章 C：吸收前一个短章后仍达标
                {"type": "text", "text": "长C", "text_level": 1},
                {"type": "text", "text": "y" * 50},
            ]
        )
        result = adapt(zip_bytes, "doc", min_char_count=20)
        # 长A 保留；短B 合并到长C → 共 2 个 chapter
        assert len(result.chapters) == 2
        assert result.chapters[0].chapter_title == "长A"
        assert result.chapters[1].chapter_title == "短B - 长C"
        # chapter_id 重排为 1, 2
        assert [c.chapter_id for c in result.chapters] == [1, 2]
        # 合并章 char_count 累加（短B 标题 + 长C 标题 + y*50）
        assert result.chapters[1].char_count == len("短B") + len("长C") + 50

    def test_merge_last_short_chapter_backward(self):
        """末尾短章向前合并到最后一个 chapter。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "长A", "text_level": 1},
                {"type": "text", "text": "x" * 50},
                # 末尾短章
                {"type": "text", "text": "短B", "text_level": 1},
            ]
        )
        result = adapt(zip_bytes, "doc", min_char_count=20)
        assert len(result.chapters) == 1
        # 末尾向前合并：标题「前 - 末尾」
        assert result.chapters[0].chapter_title == "长A - 短B"
        assert result.chapters[0].chapter_id == 1

    def test_merge_recursive(self):
        """连续短章递归合并直到达标；标题链式拼接为「A - B - C」。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "短A", "text_level": 1},
                {"type": "text", "text": "短B", "text_level": 1},
                {"type": "text", "text": "短C", "text_level": 1},
            ]
        )
        # 阈值取一个三短章合并后仍达不到的值，验证递归到只剩单个
        result = adapt(zip_bytes, "doc", min_char_count=100)
        assert len(result.chapters) == 1
        assert result.chapters[0].chapter_title == "短A - 短B - 短C"
        assert result.chapters[0].chapter_id == 1

    def test_no_merge_when_disabled(self):
        """min_char_count=0（默认）时行为与原逻辑一致：不合并、不重排。"""
        from app.agent.rag.parser.adapter import adapt

        zip_bytes = _build_mineru_zip(
            content_list=[
                {"type": "text", "text": "短A", "text_level": 1},
                {"type": "text", "text": "长B", "text_level": 1},
                {"type": "text", "text": "y" * 50},
            ]
        )
        result = adapt(zip_bytes, "doc", min_char_count=0)
        # 原行为：2 个 chapter，chapter_id 按 H1 触发顺序连号 1, 2（不重排）
        assert len(result.chapters) == 2
        assert result.chapters[0].chapter_title == "短A"
        assert result.chapters[1].chapter_title == "长B"
        assert [c.chapter_id for c in result.chapters] == [1, 2]


class TestTruncateJson:
    def test_tables_json_under_limit_unchanged(self):
        from app.agent.rag.parser.adapter import truncate_tables_json

        s = '[{"seq":0}]'
        assert truncate_tables_json(1, 0, s) == s

    def test_tables_json_over_limit_truncates_and_closes_bracket(self):
        from app.agent.rag.parser.adapter import truncate_tables_json

        huge = '[{"seq":0,"html":"' + "x" * 20000 + '"}]'
        out = truncate_tables_json(1, 0, huge)
        assert len(out) <= 16001  # 截断后 <= 16000 + "]"
        assert out.endswith("]")

    def test_images_json_under_limit_unchanged(self):
        from app.agent.rag.parser.adapter import truncate_images_json

        s = '[{"seq":0}]'
        assert truncate_images_json(1, 0, s) == s


# ==========================================
# client._build_form
# ==========================================
class TestBuildForm:
    def test_files_field_is_plural_array_semantics(self):
        """MinerU schema 要求字段名是 `files`（复数），不是 `file`。"""
        from app.agent.rag.parser.client import _build_form

        files, _ = _build_form(b"hello", "test.pdf")
        assert "files" in files
        assert "file" not in files
        # 值是 (filename, bytes) 元组
        filename, content = files["files"]
        assert filename == "test.pdf"
        assert content == b"hello"

    def test_lang_list_is_list_value_for_array_semantics(self):
        """MinerU schema 要求 `lang_list` 是数组，不是字符串 `language`。"""
        from app.agent.rag.parser.client import _build_form

        _, data = _build_form(b"hello", "test.pdf")
        assert "language" not in data
        assert isinstance(data["lang_list"], list)
        assert data["lang_list"] == ["ch"]

    def test_backend_comes_from_settings(self):
        """backend 字段从 settings.mineru_backend 读取，不再硬编码。"""
        from app.core.config import settings
        from app.agent.rag.parser.client import _build_form

        _, data = _build_form(b"x", "x.pdf")
        assert data["backend"] == settings.mineru_backend

    def test_backend_can_be_overridden_via_settings(self, monkeypatch):
        """切 MINERU_BACKEND=vlm 后，form data 应反映为 vlm。"""
        from app.core.config import settings
        from app.agent.rag.parser.client import _build_form

        monkeypatch.setattr(settings, "mineru_backend", "vlm")
        _, data = _build_form(b"x", "x.pdf")
        assert data["backend"] == "vlm"

    def test_form_produces_async_byte_stream(self):
        """回归测试：data 必须是 dict（Mapping），否则 httpx 会走 compat 分支
        生成 SyncByteStream，在 AsyncClient 上抛 RuntimeError。"""
        import httpx
        from httpx._content import AsyncByteStream
        from app.agent.rag.parser.client import _build_form

        files, data = _build_form(b"hello", "test.pdf")
        req = httpx.Request("POST", "http://x/file_parse", files=files, data=data)
        assert isinstance(req.stream, AsyncByteStream), (
            f"stream must be AsyncByteStream for AsyncClient; got {type(req.stream)}"
        )


# ==========================================
# service._parse_tables_json / _parse_images_json
# ==========================================
class TestParseInlineJson:
    def test_parse_tables_json_sorted_by_seq(self):
        from app.agent.rag.mineru_rag.service import _parse_tables_json

        raw = json.dumps(
            [
                {"seq": 5, "table_html": "<a/>", "table_markdown": ""},
                {"seq": 1, "table_html": "<b/>", "table_markdown": ""},
                {"seq": 3, "table_html": "<c/>", "table_markdown": ""},
            ]
        )
        result = _parse_tables_json(raw)
        assert [t.seq for t in result] == [1, 3, 5]

    def test_parse_tables_json_none_returns_empty(self):
        from app.agent.rag.mineru_rag.service import _parse_tables_json

        assert _parse_tables_json(None) == []
        assert _parse_tables_json("") == []

    def test_parse_tables_json_invalid_returns_empty(self):
        from app.agent.rag.mineru_rag.service import _parse_tables_json

        assert _parse_tables_json("not json") == []

    def test_parse_tables_json_bad_items_skipped(self):
        from app.agent.rag.mineru_rag.service import _parse_tables_json

        raw = json.dumps(
            [
                {"seq": 1, "table_html": "x", "table_markdown": ""},
                "not-a-dict",
                {"seq": "bad", "table_html": "y", "table_markdown": ""},
                {"seq": 2, "table_html": "z", "table_markdown": ""},
            ]
        )
        result = _parse_tables_json(raw)
        assert len(result) == 2
        assert [t.seq for t in result] == [1, 2]

    def test_parse_images_json_sorted_by_seq(self):
        from app.agent.rag.mineru_rag.service import _parse_images_json

        raw = json.dumps(
            [
                {"seq": 3, "image_sha": "c"},
                {"seq": 1, "image_sha": "a"},
            ]
        )
        result = _parse_images_json(raw)
        assert [i.seq for i in result] == [1, 3]
