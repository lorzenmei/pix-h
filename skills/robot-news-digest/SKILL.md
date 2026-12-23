---
name: robot-news-digest
description: 抓取并汇总机器人数采与机器人触觉传感领域最新的新闻/资讯(免费 RSS 源, 无需 API Key)。当用户要新闻简报、领域资讯汇总、定时新闻任务时使用。
---

# 机器人领域新闻简报

目标: 汇总「机器人数采」与「机器人触觉传感」领域**最新的 5 则**新闻/资讯。

## 数据源(逐个尝试, 单个失败/超时直接跳过, 不重试)

全部用: `curl -sL --max-time 20 -A "Mozilla/5.0" "<URL>"`(Windows 自带 curl)。
RSS 是 XML 文本, 直接阅读 `<item>` 里的 `<title>` `<link>` `<pubDate>` 即可, 无需额外解析工具。

**链接提取铁律**: 每个 `<item>` 都有属于自己的 `<link>` 字段——
**逐条对应**提取, 绝不复用/串用其它条目或频道级的链接;
Bing News 的链接是 bing 跳转链(点开即原文), 可直接使用。

1. Bing News RSS - 机器人数采(国内可达):
   https://www.bing.com/news/search?q=%E6%9C%BA%E5%99%A8%E4%BA%BA+%E6%95%B0%E6%8D%AE%E9%87%87%E9%9B%86&format=RSS
2. Bing News RSS - 触觉传感(国内可达):
   https://www.bing.com/news/search?q=%E8%A7%A6%E8%A7%89%E4%BC%A0%E6%84%9F%E5%99%A8+%E6%9C%BA%E5%99%A8%E4%BA%BA&format=RSS
3. Bing News RSS - 英文源:
   https://www.bing.com/news/search?q=robot+%22data+collection%22+OR+%22tactile+sensing%22&format=RSS
4. Google News RSS - 机器人数采(可达时使用, 超时跳过):
   https://news.google.com/rss/search?q=%E6%9C%BA%E5%99%A8%E4%BA%BA%20%E6%95%B0%E6%8D%AE%E9%87%87%E9%9B%86&hl=zh-CN&gl=CN&ceid=CN:zh-Hans
5. arXiv cs.RO(机器人学最新论文, 触觉传感常出现在 cs.RO):
   http://export.arxiv.org/rss/cs.RO
6. 机器之心: https://www.jiqizhixin.com/rss
7. 量子位: https://www.qbitai.com/feed
8. The Robot Report: https://www.therobotreport.com/feed/

## 筛选规则

- 只保留与「机器人数据采集/数据集/遥操作采集」或「触觉传感/电子皮肤/力反馈」
  **明显相关**的条目; 无关的(如工业机械臂价格新闻)一律丢弃。
- 按新近度排序(优先 pubDate 最新), 同一事件只保留一条(标题去重)。
- **禁止编造**: 只输出 RSS 原文里真实存在的条目; 数量不足 5 则时如实说明并输出实际条数。

## 输出格式

📰 机器人领域资讯简报(YYYY-MM-DD HH:MM)

1. **标题**(来源)
   一句话中文摘要(30 字内)。
   链接: <本条目自身的 link 字段原文>
2. …(共 5 则)

末尾注明: `数据源: …(成功的源) · 抓取时间: HH:MM`

## 输出自检(必须执行)

- 五条链接**互不相同**(逐条比对, 出现重复 = 提取错误, 必须回到对应
  `<item>` 重新提取该条的 `<link>`);
- 链接必须来自该条目自身的 `<link>` 字段, 禁止拼接/改写/占位;
- 某条确实无独立链接时, 标注 `(无直链)`, 不得借用其它条目的链接。
