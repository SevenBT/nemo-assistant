---
title: Markdown 完整语法测试
description: 用于检查 Markdown 渲染器对 CommonMark、GFM 与常见扩展语法的支持情况
tags: [markdown, syntax-test, 中文]
---

# Markdown 完整语法测试文档

> **使用说明**
>
> 用待测试软件打开本文件，逐节对照“渲染效果”和“源码示例”。
> 如果某一项没有按预期显示，可在文末的“支持情况记录”中标注。
>
> 不同软件默认支持的语法范围不同。CommonMark、GitHub Flavored Markdown（GFM）和第三方扩展之间存在差异，出现差异本身也是有效的测试结果。

## 目录

[TOC]

---

## 1. 标题

### 渲染效果

# 一级标题

## 二级标题

### 三级标题

#### 四级标题

##### 五级标题

###### 六级标题

一级 Setext 标题
================

二级 Setext 标题
----------------

### 带自定义 ID 的标题 {#custom-heading-id}

### 源码示例

````markdown
# 一级标题
## 二级标题
### 三级标题
#### 四级标题
##### 五级标题
###### 六级标题

一级 Setext 标题
================

二级 Setext 标题
----------------

### 带自定义 ID 的标题 {#custom-heading-id}
````

---

## 2. 段落、空白与换行

### 渲染效果

这是一个普通段落。连续的空行会被合并为段落间距。

这是第二个段落，与上一段之间有一个空行。

这是行尾使用两个空格产生的硬换行。  
这一行应该出现在下一行。

这是行尾使用反斜杠产生的硬换行。\
这一行也应该出现在下一行。

这是普通换行，
是否变成换行取决于软件是否启用了 `nl2br` 一类的扩展。

这是使用 HTML `<br>` 标签产生的换行。<br>这一行应该出现在下一行。

多个    连续空格    在普通文本中通常会折叠为一个空格。

行首缩进四个空格在 CommonMark 中会被当作缩进代码块，但部分笔记软件会将其视为普通段落。

### 源码示例

````markdown
这是一个普通段落。

这是第二个段落。

这是行尾使用两个空格产生的硬换行。  
这一行应该出现在下一行。

这是行尾使用反斜杠产生的硬换行。\
这一行也应该出现在下一行。

这是普通换行，
是否变成换行取决于软件是否启用了 nl2br 一类的扩展。

这是使用 HTML <br> 标签产生的换行。<br>这一行应该出现在下一行。
````

---

## 3. 强调、删除线与高亮

### 渲染效果

- 斜体（星号）：*这是斜体*
- 斜体（下划线）：_这也是斜体_
- 粗体（星号）：**这是粗体**
- 粗体（下划线）：__这也是粗体__
- 粗斜体：***这是粗斜体***
- 粗斜体（混合写法）：**粗体中的 _斜体_**
- 删除线：~~这是删除线~~
- 高亮（扩展语法）：==这是高亮文本==
- 上标（扩展语法）：X^2^ + Y^2^ = Z^2^
- 下标（扩展语法）：H~2~O 和 CO~2~
- 嵌套强调：**粗体包含 *斜体* 内容**
- 词内下划线：snake_case_name 不应被误解析为斜体

### 源码示例

````markdown
*这是斜体*
_这也是斜体_

**这是粗体**
__这也是粗体__

***这是粗斜体***
**粗体中的 _斜体_**

~~这是删除线~~
==这是高亮文本==
X^2^ + Y^2^ = Z^2^
H~2~O 和 CO~2~

**粗体包含 *斜体* 内容**
snake_case_name
````

---

## 4. 行内代码与代码块

### 4.1 行内代码

使用反引号包裹：`inline code`、`print("Hello, world!")`、`a + b = c`。

包含一个反引号的行内代码：``使用反引号 ` 包裹代码``。

代码中的 Markdown 符号不会生效：`**不会加粗**`、`[不会变成链接](https://example.com)`、`# 不会变成标题`。

````markdown
使用反引号包裹：`inline code`

包含一个反引号：``使用反引号 ` 包裹代码``

代码中的符号不会生效：`**不会加粗**`
````

### 4.2 围栏代码块

```python
from datetime import datetime

def greet(name: str) -> str:
    now = datetime.now().strftime("%H:%M:%S")
    return f"Hello, {name}! 当前时间：{now}"

print(greet("Markdown"))
```

~~~javascript
const features = ["标题", "列表", "表格", "代码块"];
console.log(features.map((item) => `- ${item}`).join("\n"));
~~~

```json
{
  "name": "markdown-syntax-test",
  "enabled": true,
  "items": [1, 2, 3],
  "nested": {
    "note": "支持 JSON 语法高亮时，不同 token 应显示不同颜色"
  }
}
```

```
没有语言标识的普通代码块
保留所有缩进与 Markdown 符号：**不会加粗**
```

````markdown
外层使用四个反引号，内部可以包含三个反引号：

```python
print("嵌套代码块")
```
````

以下两个围栏分别测试“代码块标题”与“高亮行”元数据，部分渲染器支持。若软件不支持，可能显示原始标记，或把两个示例合并显示：

```python title="hello.py"
print("Hello, Markdown!")
```

```python {1,3}
def hello():
    message = "Markdown"
    return message
```

### 4.3 缩进代码块

    function indentedCode() {
        return "CommonMark 缩进代码块";
    }

> 注意：本仓库当前预览组件禁用了缩进代码块。如果此行显示为普通段落或保留缩进文本，属于该软件的配置差异。

### 源码示例

````markdown
```python
print("Hello, Markdown!")
```

~~~javascript
console.log("波浪线围栏");
~~~

    function indentedCode() {
        return "CommonMark 缩进代码块";
    }
````

---

## 5. 引用与提示块

### 5.1 普通引用与嵌套引用

> 这是一段普通引用。
>
> 引用可以包含多个段落。

> 第一层引用
>
> > 第二层嵌套引用
> >
> > - 引用中的列表项 A
> > - 引用中的列表项 B
>
> ```python
> print("引用中的代码块")
> ```

### 5.2 GitHub 风格提醒块

> [!NOTE]
> 这是一条 NOTE 提示。

> [!TIP]
> 这是一条 TIP 提示。

> [!IMPORTANT]
> 这是一条 IMPORTANT 提示。

> [!WARNING]
> 这是一条 WARNING 警告。

> [!CAUTION]
> 这是一条 CAUTION 警告。

### 5.3 MkDocs / Obsidian 风格提示块

> [!tip] 自定义标题的 Obsidian 提示块
> 支持该扩展时，这里会显示带标题的彩色提示块。

!!! note "MkDocs Material 提示块"
    支持该扩展时，这里会显示标题和正文。
    不支持时，可能显示为普通段落或缩进代码块。

### 源码示例

````markdown
> 第一层引用
>
> > 第二层嵌套引用
>
> ```python
> print("引用中的代码块")
> ```

> [!NOTE]
> 这是一条 NOTE 提示。

!!! note "MkDocs Material 提示块"
    支持该扩展时，这里会显示标题和正文。
````

---

## 6. 列表与任务列表

### 6.1 无序列表

- 第一项
- 第二项
  - 子项 A
    - 孙项 A1
    - 孙项 A2
  - 子项 B
- 第三项

使用不同标记的列表：

* 星号列表项
* 第二个星号列表项

+ 加号列表项
+ 第二个加号列表项

### 6.2 有序列表

1. 第一步
2. 第二步
   1. 子步骤 2.1
   2. 子步骤 2.2
3. 第三步

从指定数字开始的列表：

7. 第七项
8. 第八项
9. 第九项

使用右括号的列表（部分渲染器支持）：

1) 第一项
2) 第二项

### 6.3 紧凑列表与宽松列表

紧凑列表：

- 紧凑项一
- 紧凑项二
- 紧凑项三

宽松列表：

- 第一段内容。

  第二段内容，仍属于同一个列表项。

- 另一个列表项。

### 6.4 包含代码与引用的列表

1. 列表项中的引用：

   > 这是一段位于列表项中的引用。

2. 列表项中的代码：

   ```python
   print("列表中的代码块")
   ```

3. 列表项中的分隔线：

   ---

### 6.5 任务列表（GFM）

- [x] 已完成任务
- [ ] 未完成任务
- [ ] 包含 **粗体** 与 `代码` 的任务
  - [x] 已完成子任务
  - [ ] 未完成子任务

### 源码示例

````markdown
- 第一项
- 第二项
  - 子项 A
  - 子项 B

1. 第一步
2. 第二步

7. 第七项
8. 第八项

- [x] 已完成任务
- [ ] 未完成任务
````

---

## 7. 链接

### 7.1 行内链接

- 普通链接：[Example 网站](https://example.com)
- 带标题的链接：[CommonMark 规范](https://commonmark.org "CommonMark 官方网站")
- 带格式的链接：[**粗体链接** 与 `代码`](https://example.com)
- 尖括号包裹地址：[尖括号包裹的相对地址](<development-notes.md>)
- 相对链接：[贡献指南](../../CONTRIBUTING.md)
- 相对链接（带锚点）：[提交规范](../../CONTRIBUTING.md#commits--prs)
- 同目录相对链接：[开发说明](development-notes.md)
- 本文锚点：[跳转到自定义 ID](#custom-heading-id)
- 邮箱链接：[发送邮件](mailto:user@example.com)

### 7.2 自动链接与裸链接

- 尖括号自动链接：<https://example.com>
- 尖括号邮箱自动链接：<user@example.com>
- GFM 裸链接自动识别：https://example.com/path?query=markdown&lang=zh
- GFM 裸邮箱自动识别：user@example.com

### 7.3 引用式链接

- 完整引用式链接：[访问仓库主页][repo-home]
- 折叠引用式链接：[Markdown 规范][]
- 快捷引用式链接：[CommonMark]

[repo-home]: https://github.com/ "仓库主页"
[Markdown 规范]: https://commonmark.org/ "CommonMark"
[CommonMark]: https://commonmark.org/

### 7.4 其他链接形式

- 转义方括号：\[这不是链接](https://example.com)
- 包含括号的地址：[Wikipedia](https://zh.wikipedia.org/wiki/Markdown_(标记语言))
- Wiki-link（Obsidian / 本应用扩展）：[[项目首页]]、[[项目首页|显示文本]]
- 页内跳转：[返回目录](#目录)

### 源码示例

````markdown
[Example 网站](https://example.com)
[CommonMark 规范](https://commonmark.org "CommonMark 官方网站")
[贡献指南](../../CONTRIBUTING.md)
<https://example.com>
<user@example.com>
[访问仓库主页][repo-home]

[repo-home]: https://github.com/ "仓库主页"
````

---

## 8. 图片

### 8.1 行内图片与图片标题

![Markdown 测试占位图](https://placehold.co/640x160/png?text=Markdown+Image "图片标题示例")

### 8.2 带链接的图片

[![可点击的徽章图片](https://placehold.co/320x80/png?text=Clickable+Badge)](https://example.com)

### 8.3 引用式图片

![引用式测试图片][img-ref]

[img-ref]: https://placehold.co/480x120/png?text=Reference+Image "引用式图片"

### 8.4 HTML 图片

<img src="https://placehold.co/480x120/png?text=HTML+Image" alt="HTML 图片" title="HTML img 标签" width="480" height="120">

### 源码示例

````markdown
![Markdown 测试占位图](https://placehold.co/640x160/png?text=Markdown+Image "图片标题示例")

[![可点击的徽章图片](https://placehold.co/320x80/png?text=Clickable+Badge)](https://example.com)

![引用式测试图片][img-ref]

[img-ref]: https://placehold.co/480x120/png?text=Reference+Image "引用式图片"
````

> 若软件禁止加载网络图片，上面可能显示替代文本、破图图标或空白，这属于网络策略或隐私设置差异。

---

## 9. 表格

### 9.1 基本表格与对齐

| 默认对齐 | 左对齐 | 居中对齐 | 右对齐 |
| --- | :--- | :---: | ---: |
| 文本 | 左对齐文本 | 居中文本 | 12345 |
| 第二行 | `行内代码` | **粗体** | 67890 |
| 第三行 | [链接](https://example.com) | ~~删除线~~ | 3.14159 |

### 9.2 表格中的特殊内容

| 测试项 | 内容 | 预期 |
| --- | --- | --- |
| 转义管道符 | A \| B | 显示一个竖线 |
| 行内代码中的管道符 | `a \| b` | 作为单元格内容显示 |
| HTML 换行 | 第一行<br>第二行 | 单元格内换行 |
| 图片 | ![小图](https://placehold.co/80x30/png?text=img) | 表格中的图片 |

### 9.3 紧凑表格

列 A | 列 B | 列 C
--- | :---: | ---:
值 1 | 值 2 | 值 3

### 源码示例

````markdown
| 默认对齐 | 左对齐 | 居中对齐 | 右对齐 |
| --- | :--- | :---: | ---: |
| 文本 | 左对齐文本 | 居中文本 | 12345 |

列 A | 列 B | 列 C
--- | :---: | ---:
值 1 | 值 2 | 值 3
````

---

## 10. 分隔线

### 渲染效果

上方是第一条分隔线。

---

上方是第二条分隔线。

***

上方是第三条分隔线。

___

上方是第四条分隔线。

### 源码示例

````markdown
---

***

___
````

---

## 11. 转义字符与 HTML 实体

### 11.1 反斜杠转义

以下字符都应当显示为普通字符：

\*不是斜体\*、\_不是斜体\_、\*\*不是粗体\*\*、\# 不是标题、\[不是链接](https://example.com)、\`不是代码\`、\~不是删除线\~。

转义反斜杠本身：\\

可转义的常见标点：\! \" \# \$ \% \& \' \( \) \* \+ \, \- \. \/ \: \; \< \= \> \? \@ \[ \\ \] \^ \_ \` \{ \| \} \~。

### 11.2 HTML 实体与特殊字符

- 命名实体：&copy; &reg; &trade; &mdash; &ndash; &hellip; &laquo; &raquo;
- 十进制数字实体：&#169; &#8212; &#128512;
- 十六进制数字实体：&#x00A9; &#x2014; &#x1F600;
- 不换行空格：Markdown&nbsp;测试
- 小于号与大于号：5 &lt; 10 且 10 &gt; 5
- 与号：A &amp;&amp; B
- 引号：&quot;双引号&quot; 与 &apos;单引号&apos;
- 需要转义的原始符号：5 < 10，a > b，A & B

### 源码示例

````markdown
\*不是斜体\* \[不是链接](https://example.com)
&copy; &#169; &#x00A9; &nbsp; &lt; &gt; &amp;
````

---

## 12. 内联 HTML 与原始 HTML 块

### 12.1 行内 HTML

- 键盘按键：<kbd>Ctrl</kbd> + <kbd>Shift</kbd> + <kbd>P</kbd>
- 高亮标记：<mark>HTML 高亮文本</mark>
- 上标与下标：H<sub>2</sub>O、X<sup>2</sup> + Y<sup>2</sup>
- 插入与删除：<ins>插入文本</ins>、<del>删除文本</del>
- 缩写提示：<abbr title="HyperText Markup Language">HTML</abbr>
- 样式文本：<span style="color: #d73a49; font-weight: bold;">红色粗体文本</span>
- HTML 链接：<a href="https://example.com" title="HTML 链接">点击访问</a>
- 小型文本与居中文本：<small>小号文本</small>、<center>居中文本</center>

### 12.2 原始 HTML 块

<div align="center">
  <strong>居中对齐的 HTML 块</strong><br>
  <em>块内换行使用 br 标签</em>
</div>

<table>
  <thead>
    <tr>
      <th>HTML 表格列 A</th>
      <th>HTML 表格列 B</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>内容 A</td>
      <td>内容 B</td>
    </tr>
  </tbody>
</table>

<details>
<summary>点击展开测试</summary>

这里是折叠区域内的内容。

- 列表项 A
- 列表项 B

</details>

<!-- 这是一段 HTML 注释，正常渲染时不应显示 -->

### 源码示例

````markdown
<kbd>Ctrl</kbd> + <kbd>C</kbd>

<mark>高亮文本</mark>

<details>
<summary>点击展开</summary>

折叠内容

</details>

<!-- 注释内容 -->
````

---

## 13. 常见扩展语法

### 13.1 脚注

这是一段包含脚注的文本[^1]，这里还有一个具名脚注[^note]。

[^1]: 这是编号为 1 的脚注内容。
[^note]: 这是具名脚注，支持脚注扩展的渲染器会在文末生成脚注区域和返回链接。

### 13.2 定义列表

苹果
: 一种常见水果。

Markdown
: 一种轻量级标记语言。
: 可以用纯文本编写并转换为 HTML 等格式。

### 13.3 缩写定义

HTML 和 CSS 是 Web 开发中的基础技术。

*[HTML]: HyperText Markup Language
*[CSS]: Cascading Style Sheets

### 13.4 数学公式

行内公式（美元符号）：$E = mc^2$

行内公式（圆括号）：\(a^2 + b^2 = c^2\)

块级公式（美元美元）：

$$
\int_{-\infty}^{\infty} e^{-x^2} \, dx = \sqrt{\pi}
$$

块级公式（方括号）：

\[
\sum_{i=1}^{n} i = \frac{n(n+1)}{2}
\]

围栏数学公式：

```math
\lim_{x \to 0} \frac{\sin x}{x} = 1
```

### 13.5 Mermaid 图表

```mermaid
graph TD
    A[打开 Markdown 文件] --> B{渲染是否成功?}
    B -- 是 --> C[查看渲染效果]
    B -- 否 --> D[记录到支持情况表]
    C --> E[完成测试]
    D --> E
```

```mermaid
sequenceDiagram
    participant U as 用户
    participant M as Markdown 渲染器
    U->>M: 输入 Markdown 文本
    M-->>U: 返回 HTML 或富文本
```

### 13.6 Emoji 与 Unicode

- Emoji 短代码（部分渲染器支持）：:smile: :rocket: :warning: :white_check_mark:
- Unicode Emoji：😀 🚀 ⚠️ ✅ 🎉
- 多语言文本：中文、English、日本語、한국어、العربية、हिन्दी、Русский
- 组合字符：é（e + U+0301 组合重音符）
- 全角标点：「引号」、【括号】、，。！？

### 13.7 Wiki-link 与嵌入语法

- 简单 Wiki-link：[[项目首页]]
- 带显示文本的 Wiki-link：[[项目首页|首页]]
- 带标题的 Wiki-link（部分扩展支持）：[[项目首页#简介]]
- 嵌入笔记/图片（Obsidian 语法）：![[附件.png]]

### 13.8 TOC 标记

本文顶部的“目录”使用了 `[TOC]` 标记。支持该扩展时，它会根据标题自动生成目录；不支持时会直接显示 `[TOC]` 文本。

### 13.9 YAML Front Matter

本文开头包含一段 YAML Front Matter。支持该扩展的软件会将它解析为文档元数据；不支持时，可能会将其显示为分隔线、标题或普通文本。

### 源码示例

````markdown
这是一段带脚注的文本[^1]。

[^1]: 脚注内容。

行内公式：$E = mc^2$

$$
\int_0^1 x^2 \, dx = \frac{1}{3}
$$

```mermaid
graph LR
    A[开始] --> B[结束]
```

:smile: [[项目首页|首页]]
````

---

## 14. 综合嵌套测试

> ### 引用中的标题
>
> 1. 引用中的有序列表
>    - [x] 嵌套任务项
>    - [ ] 另一个任务项
>
>    > 更深一层的引用
>    >
>    > | 列 A | 列 B |
>    > | --- | ---: |
>    > | 值 1 | 100 |
>
> 2. 引用中的第二项
>
>    ```json
>    {"nested": true}
>    ```

---

## 15. 长文本、换行与边界情况

这是一段较长的中文文本，用于测试自动换行、行高、标点避头尾以及中英文混排效果。Markdown 是一种轻量级标记语言，它允许人们使用易读易写的纯文本格式编写文档，然后转换成结构化的 HTML 文档。A quick brown fox jumps over the lazy dog. 1234567890。

这是包含较长链接的文本：[一个非常长的示例链接](https://example.com/very/long/path/segment-one/segment-two/segment-three?query=markdown-test&lang=zh-CN&mode=render)。

这是一段没有空格的超长字符串：`ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789`。

> 引用中的长文本应当在引用区域内自动换行，并保持左侧引用标记的缩进。引用中的长文本应当在引用区域内自动换行，并保持左侧引用标记的缩进。

特殊字符组合：`!@#$%^&*()_+-=[]{}|;:'",.<>/?\~`。

中英文标点混排：你好，world！Markdown（语法）测试：

---

## 16. 支持情况记录

将下列项目逐项对照后勾选。支持但显示样式不同、需要插件、或完全无法识别时，可以在旁边补充说明。

### 基础语法

- [ ] ATX 标题（`#` 至 `######`）
- [ ] Setext 标题（`===` / `---`）
- [ ] 普通段落与空行
- [ ] 行尾两个空格硬换行
- [ ] 行尾反斜杠硬换行
- [ ] 普通换行自动转 `<br>`
- [ ] 斜体 `*` 与 `_`
- [ ] 粗体 `**` 与 `__`
- [ ] 粗斜体 `***`
- [ ] 删除线 `~~`
- [ ] 行内代码
- [ ] 围栏代码块（反引号）
- [ ] 围栏代码块（波浪线）
- [ ] 代码语言高亮
- [ ] 缩进代码块
- [ ] 引用与嵌套引用
- [ ] 无序列表与嵌套
- [ ] 有序列表与嵌套
- [ ] 宽松列表
- [ ] 列表内引用、代码与分隔线
- [ ] 分隔线

### 链接、图片与表格

- [ ] 行内链接与链接标题
- [ ] 自动链接
- [ ] 裸链接自动识别
- [ ] 引用式链接
- [ ] 相对链接
- [ ] 页内锚点
- [ ] Wiki-link
- [ ] 行内图片与图片标题
- [ ] 带链接的图片
- [ ] 引用式图片
- [ ] HTML 图片
- [ ] 基本表格
- [ ] 表格对齐
- [ ] 表格内代码、链接与换行
- [ ] 紧凑表格

### HTML 与文本处理

- [ ] 反斜杠转义
- [ ] 命名 HTML 实体
- [ ] 十进制与十六进制实体
- [ ] 行内 HTML（`kbd`、`mark`、`sub`、`sup`、`span` 等）
- [ ] 原始 HTML 块
- [ ] `<details>` 折叠块
- [ ] HTML 注释不显示
- [ ] 长文本自动换行
- [ ] 中文与多语言排版

### 扩展语法

- [ ] Front Matter
- [ ] `[TOC]` 自动目录
- [ ] 脚注
- [ ] 定义列表
- [ ] 缩写定义
- [ ] 高亮 `==文本==`
- [ ] 上标与下标
- [ ] Emoji 短代码
- [ ] Unicode Emoji
- [ ] 任务列表
- [ ] GitHub 提醒块（NOTE / TIP / WARNING 等）
- [ ] MkDocs / Obsidian 提示块
- [ ] 行内数学公式
- [ ] 块级数学公式
- [ ] Mermaid 图表
- [ ] 自定义标题 ID
- [ ] 代码块标题或高亮行元数据

### 测试结论

- 测试软件与版本：
- 测试日期：
- 已知不支持的语法：
- 显示异常的语法：
- 备注：
