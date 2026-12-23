---
name: image-studio
description: 用编程方式绘制图表/示意图(matplotlib/Pillow), 并识别、理解、比对图片(pix 原生多模态读图 + 像素级分析)。绘图、画图、看图、读图、比对图片、截图分析时使用。
---

# 绘图与图像理解工作室

两大能力: **A. 编程绘图** 与 **B. 图片识别理解**。

## A. 编程绘图(matplotlib)

前置检查: `python -c "import matplotlib"` 失败 → `pip install matplotlib`。

**中文字体(Windows 必做, 否则中文变方块)**:
```python
import matplotlib
plt = matplotlib.pyplot
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False
```

绘图规则:
- 一律 `plt.savefig("输出.png", dpi=150, bbox_inches="tight")` 保存文件;
  **禁止 plt.show()**(阻塞且无窗口环境会卡住)
- 把保存路径告知用户(pix 可直接显示图片文件)
- 常用: 折线/柱状/散点/饼图/直方图/热力图(plt.imshow)/多子图(plt.subplots)
- 加分项: 标题与轴标签、plt.grid(alpha=0.3)、图例 loc="best"、
  数据标注(plt.annotate)
- 流程/架构示意图: matplotlib patches(FancyBboxPatch + FancyArrowPatch),
  复杂拓扑可输出 Mermaid 文本

## B. 图片识别与理解

1. **直接看图(首选)**: 用 read 工具读取图片路径——pix 原生多模态,
   支持 png/jpg/webp/gif/bmp/pdf/音视频; 用户粘贴到对话的图片已在上下文中。
2. **像素级分析(Pillow)**: `pip install pillow`
   - 尺寸/格式/模式: Image.open(p).size, .format, .mode
   - 主色调统计、缩放/旋转/裁剪/拼贴
   - **区域细看**: 大图先裁剪出关键区域保存成小图, 再用 read 看小图
   - 截图对比: 相同尺寸两图做逐像素 diff, 把差异区域框出来再看
3. **多图对比**: 逐张 read 后横向总结差异(布局/文字/数据点)。

## 输出要求

- 绘图: 保存文件 + 告知**绝对路径** + 一句话说明图中内容
- 理解: 结构化输出(对象/文字内容/数据/异常点), 不确定处明说
