# Markdown 渲染测试笔记

### 带自定义 ID 的 ATX 标题 {#custom-heading-id}

这份文档用来检查 Nemo 笔记工作区的实时预览。它包含常见 Markdown、GitHub 风格扩展、边界情况和明确标出的不支持语法。

## 1. 标题与段落

# 一级标题
## 二级标题
### 三级标题
#### 四级标题
##### 五级标题
###### 六级标题

Setext 标题测试
=================

次级 Setext 标题 {#setext-heading-id}
-----------------

这是第一段。

这是第二段，包含中文、English、数字 123 和连续的
软换行，用来观察换行处理。

## 2. 行内格式

**粗体**，__双下划线粗体__，*斜体*，_下划线斜体_，***粗斜体***，~~删除线~~，`行内代码`，普通文字。

转义字符：\*星号不是斜体\*，\# 不是标题，\| 是竖线。

脚注写法[^render-note]。

中文标点旁的斜体：前缀（*这段应为斜体*），后缀。扩展高亮：==这段应高亮==。

## 3. 链接与图片

行内链接：[Markdown 指南](https://www.markdownguide.org/ "链接标题")。

自动链接：https://example.com/path?q=markdown 和邮箱 <hello@example.com>。

引用式链接：[项目主页][project]，也可使用 [shortcut]。

[project]: https://example.com/project "项目主页"
[shortcut]: https://example.com/shortcut
[local-image]: images/example.png "示例图片"

引用式图片：![引用图片][local-image]。

Wiki 链接：[[另一个笔记]]，带别名 [[目标笔记|显示名称]]。

远程图片占位测试：![远程图片](https://example.com/image.png)

## 4. 列表

无序列表：
- 苹果
- 香蕉
  - 小香蕉
  - 另一种小香蕉
    - 更深一层
- 橙子

有序列表：
1. 准备材料
2. 执行步骤
   1. 子步骤甲
   2. 子步骤乙
3. 检查结果

混合标记列表：
+ 加号标记
* 星号标记
- 减号标记

任务列表：
- [ ] 待办任务
- [x] 已完成任务
- [X] 大写完成标记

## 5. 引用与分隔线

> 一级引用，包含**粗体**。
> 第二行仍属于引用。
>
> - 引用中的列表项目
> - 第二个引用项目

> [!NOTE]
> NOTE 提示块支持多行内容。
> 第二行继续显示。

> [!TIP] 直接跟随标题内容的 TIP。

> [!IMPORTANT]
> 重要提示。

> [!WARNING]
> 警告内容。

> [!CAUTION]
> 注意事项。
>
> > 嵌套引用。
> 引用块中还有一行。
>
> 引用块中的**多行段落**应保持在同一引用容器内。

---

***

___

## 6. 代码

行内代码示例 `const answer = 42;`。

```python
def greet(name: str) -> str:
    return f"你好，{name}!"

print(greet("Markdown"))
```

~~~javascript
const features = ["标题", "表格", "代码"];
console.log(features.join(", "));
~~~

    缩进代码块写法。

多行段落第一行
多行段落第二行，两个空格后有硬换行。  
硬换行的第二行。

- 父列表项
  - 嵌套列表项
    - 更深的嵌套项
    - [ ] 嵌套任务项
  - 第二个子项
- 另一个父列表项

## 7. 表格

| 功能 | 状态 | 备注 |
| :--- | :---: | ---: |
| 标题 | 支持 | 六级标题 |
| 表格 | 待验证 | 对齐方式 |
| 数学 | 可能不支持 | `$x^2$` |

单列与行内格式：

| 项目 | 说明 |
| --- | --- |
| **粗体单元格** | `code` |
| [链接](https://example.com) | 删除线 ~~文字~~ |

## 8. 数学与特殊内容

行内数学 `$E = mc^2$` 和 `\(a^2+b^2=c^2\)`。

块级数学：

$$
\int_0^1 x^2 \, dx = \frac{1}{3}
$$

脚注定义[^render-note]：脚注内容用于确认引用语法是否可见。

## 9. 原始 HTML 与安全性

允许的行内 HTML：<kbd>Ctrl</kbd> + <kbd>S</kbd>，<sup>上标</sup>，<sub>下标</sub>。
语义 HTML：<abbr title="Hypertext Markup Language">HTML</abbr>，<mark>标记文本</mark>，<q>短引用</q>。
允许内联样式：<span style="color: rgb(190, 20, 30); font-weight: 700;">红色粗体文本</span>。
邮箱链接：[联系支持](mailto:support@example.com)。

块级 HTML 表格：

<table>
<tr><th>名称</th><th>值</th></tr>
<tr><td>渲染器</td><td>实时预览</td></tr>
</table>

脚本安全测试（应该作为文本或被移除）：<script>alert("不应执行")</script>

## 10. 空行、缩进和边界

下面一行有两个尾随空格，按标准 Markdown 应形成硬换行。  
这是硬换行后的文本。

下面是普通段落。
    这是四空格缩进文本。

连续分隔线边界：

---

文档结束。

[^render-note]: 本脚注用于检测脚注扩展的支持情况。
    续行内容带有**粗体**。
    第二个续行。
