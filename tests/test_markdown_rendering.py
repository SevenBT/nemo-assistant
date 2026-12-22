from pathlib import Path

from app.ui.notes_workspace import NotesWorkspace


def test_markdown_fixture_renders_supported_blocks_and_table_source_lines(qtbot, notes):
    source = Path(__file__).parent / "fixtures" / "markdown_rendering_test.md"
    note = notes.create("Markdown rendering regression", source.read_text(encoding="utf-8"))
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(1200, 800)
    workspace.show()
    qtbot.waitUntil(lambda: workspace._editor._bridge._editor_ready, timeout=15000)
    workspace._load_note(note.id)
    qtbot.waitUntil(lambda: workspace._editor._bridge._editor_ready, timeout=5000)

    def evaluate(script):
        with qtbot.waitCallback(timeout=5000) as result:
            workspace._editor._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.cm-scroller'))"))
    assert evaluate("getComputedStyle(document.querySelector('.cm-scroller')).fontSynthesis") == "weight style"
    dimensions = evaluate("(() => { const e = document.querySelector('.cm-scroller'); e.style.height = '500px'; e.style.maxHeight = '500px'; e.style.overflowY = 'auto'; return [e.scrollHeight, e.clientHeight]; })()")
    seen = {}
    table_rows = {}
    for top in range(0, dimensions[0] + dimensions[1], max(250, int(dimensions[1] * 0.7))):
        evaluate(f"(() => {{ const e = document.querySelector('.cm-scroller'); e.scrollTop = {top}; return e.scrollTop; }})()")
        qtbot.wait(60)
        visible = evaluate("[...document.querySelectorAll('.md-rendered-line, .md-rendered-block')].map(e => e.outerHTML)")
        seen.update({html: html for html in visible})
        rows = evaluate("""[...document.querySelectorAll('tr[data-source-line]')].map(row => ({
            cells: [...row.children].map(cell => cell.textContent),
            sourceLine: Number(row.dataset.sourceLine),
        }))""")
        table_rows.update({"|".join(row["cells"]): row["sourceLine"] for row in rows})
    evaluate("(() => { const e = document.querySelector('.cm-scroller'); e.scrollTop = 1000000; return e.scrollTop; })()")
    qtbot.wait(100)
    visible = evaluate("[...document.querySelectorAll('.md-rendered-line, .md-rendered-block')].map(e => e.outerHTML)")
    seen.update({html: html for html in visible})
    evaluate("(() => { const e = document.querySelector('.cm-scroller'); e.scrollTop = 0; return true; })()")
    html = "".join(seen)
    from bs4 import BeautifulSoup
    rendered = BeautifulSoup(html, "html.parser")
    assert len(rendered.select("h1,h2,h3,h4,h5,h6")) == 19
    assert len(rendered.select(".md-rendered-setext h1")) == 1
    assert len(rendered.select(".md-rendered-setext h2")) == 1
    assert rendered.select_one("h3#custom-heading-id").get_text() == "带自定义 ID 的 ATX 标题"
    assert rendered.select_one("h2#setext-heading-id").get_text() == "次级 Setext 标题"
    copied_heading = evaluate("""(() => {
        const heading = document.querySelector('.md-rendered-line h3#custom-heading-id');
        const range = document.createRange();
        range.selectNodeContents(heading);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        let copied = '';
        const event = new Event('copy', { bubbles: true, cancelable: true });
        Object.defineProperty(event, 'clipboardData', {
            value: { setData: (_type, value) => { copied = value; } },
        });
        heading.dispatchEvent(event);
        selection.removeAllRanges();
        selection.removeAllRanges();
        return copied;
    })()""")
    assert copied_heading == "### 带自定义 ID 的 ATX 标题 {#custom-heading-id}"
    assert [heading.get_text() for heading in rendered.select(".md-rendered-setext h1, .md-rendered-setext h2")] == [
        "Setext 标题测试",
        "次级 Setext 标题",
    ]
    assert len(rendered.select("table")) == 3
    assert len(rendered.select("pre")) == 4
    assert len(rendered.select(".md-task-checkbox")) == 4
    assert len(rendered.select("em")) >= 3
    assert rendered.select_one(".md-markdown-highlight").get_text() == "这段应高亮"
    assert len(rendered.select("a")) == 11
    assert len(rendered.select(".md-reference-link")) == 2
    assert [link.get("href") for link in rendered.select(".md-reference-link")] == [
        "https://example.com/project",
        "https://example.com/shortcut",
    ]
    assert rendered.select_one('img[alt="引用图片"]') is not None
    assert "mailto:support@example.com" in [link.get("href") for link in rendered.select("a[href^='mailto:']")]
    assert len(rendered.select(".md-footnote-ref")) == 2
    assert len(rendered.select(".md-footnote-definition")) == 1
    assert [link.get("href") for link in rendered.select(".md-footnote-ref a")] == [
        "#md-footnote-1",
        "#md-footnote-1",
    ]
    footnote_text = rendered.select_one(".md-footnote-definition-line")
    assert "续行内容带有" in footnote_text.get_text()
    assert "第二个续行" in footnote_text.get_text()
    assert footnote_text.select_one("strong") is not None
    assert len(rendered.select(".md-math-inline")) == 2
    assert len(rendered.select(".md-math-block")) == 1
    assert [math.get_text() for math in rendered.select(".md-math-inline math annotation")] == [
        "E = mc^2",
        "a^2+b^2=c^2",
    ]
    assert "int_0^1" in rendered.select_one(".md-math-block math[display='block'] annotation").get_text()
    assert rendered.select(".md-math-inline math msup")
    assert len(rendered.select(".md-rendered-html")) == 1
    assert rendered.select_one(".md-rendered-html table").get_text("", strip=True) == "名称值渲染器实时预览"
    assert len(rendered.select("kbd")) == 2
    assert rendered.select_one('abbr[title="Hypertext Markup Language"]') is not None
    styled_text = rendered.find("span", string="红色粗体文本")
    assert styled_text is not None
    assert "color: rgb(190, 20, 30)" in styled_text.get("style", "")
    assert "font-weight: 700" in styled_text.get("style", "")
    assert rendered.select_one("mark") is not None
    assert rendered.select_one("q") is not None
    assert len(rendered.select(".md-rendered-list ul ul ul")) >= 1
    assert rendered.select_one(".md-rendered-quote blockquote blockquote") is not None
    alerts = rendered.select(".md-rendered-quote.md-alert")
    assert [alert.get("class")[-1] for alert in alerts] == [
        "md-alert-note", "md-alert-tip", "md-alert-important", "md-alert-warning", "md-alert-caution",
    ]
    assert [alert.select_one(".md-alert-title").get_text() for alert in alerts] == [
        "Note", "Tip", "Important", "Warning", "Caution",
    ]
    assert "[!NOTE]" not in alerts[0].get_text()
    assert "第二行继续显示" in alerts[0].get_text()
    assert rendered.select_one(".md-rendered-paragraph br") is not None
    assert len(rendered.select("blockquote")) == 7
    assert len(rendered.select("blockquote blockquote")) == 1
    assert len(rendered.select("hr")) == 4
    assert not rendered.select("script")
    assert table_rows == {
        "功能|状态|备注": 146,
        "标题|支持|六级标题": 148,
        "表格|待验证|对齐方式": 149,
        "数学|可能不支持|$x^2$": 150,
        "项目|说明": 154,
        "粗体单元格|code": 156,
        "链接|删除线 文字": 157,
    }
    evaluate("(() => { const scroller = document.querySelector('.cm-scroller'); scroller.scrollTop = 0; return true; })()")
    qtbot.wait(100)
    drag_result = evaluate("""(() => {
        const lines = [...document.querySelectorAll('.md-rendered-line')].filter(line => line.textContent.trim());
        const first = lines[0];
        const second = lines[1];
        const firstRect = first.getBoundingClientRect();
        const secondRect = second.getBoundingClientRect();
        const start = { x: firstRect.left + 12, y: firstRect.top + firstRect.height / 2 };
        const end = { x: secondRect.left + 24, y: secondRect.top + secondRect.height / 2 };
        first.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, clientX: start.x, clientY: start.y }));
        window.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, button: 0, clientX: end.x, clientY: end.y }));
        window.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, clientX: end.x, clientY: end.y }));
        return {
            selectedLines: [first, second].map(line => line.classList.contains('md-preview-drag-selected')),
            stillRendered: [first, second].every(line => line.isConnected && line.classList.contains('md-rendered-line')),
            sourceLines: [first, second].map(line => Number(line.dataset.sourceLine)),
        };
    })()""")
    assert drag_result["selectedLines"] == [True, True]
    assert drag_result["stillRendered"] is True
    evaluate("(() => { const scroller = document.querySelector('.cm-scroller'); scroller.scrollTop = scroller.scrollHeight; return true; })()")
    qtbot.wait(100)
    evaluate("(() => { const scroller = document.querySelector('.cm-scroller'); scroller.scrollTop = 0; return true; })()")
    qtbot.wait(100)
    source_lines_js = str(drag_result["sourceLines"])
    assert evaluate(f"""(() => {{
        const sourceLines = new Set({source_lines_js});
        return [...document.querySelectorAll('.md-rendered-line')]
            .filter(line => sourceLines.has(Number(line.dataset.sourceLine)))
            .map(line => line.classList.contains('md-preview-drag-selected'));
    }})()""") == [True, True]
    evaluate("(() => { const scroller = document.querySelector('.cm-scroller'); scroller.scrollTop = scroller.scrollHeight * 0.7; return scroller.scrollTop; })()")
    qtbot.wait(100)
    assert evaluate("""(() => {
        const task = [...document.querySelectorAll('.md-rendered-list input.md-task-checkbox')]
            .find(input => input.getAttribute('aria-label') === '嵌套任务项');
        if (!task) return [...document.querySelectorAll('.md-task-checkbox')]
            .map(input => [input.getAttribute('aria-label'), input.parentElement?.outerHTML.slice(0, 100)]);
        task.click();
        return task.checked;
    })()""") is True
    qtbot.waitUntil(
        lambda: "- [x] 嵌套任务项" in evaluate("window.nemoNotes.requestSnapshot().content"),
        timeout=5000,
    )
    workspace.close()
