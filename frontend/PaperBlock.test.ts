import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import PaperBlock from "./PaperBlock.vue";
import type { DocumentBlock } from "./types";

function heading(level: number): DocumentBlock {
  return {
    id: `heading-${level}`,
    kind: "heading",
    page: 0,
    level,
    source: "Source heading",
    segment_id: `heading-${level}.text`,
    asset: "",
    caption_source: "",
    caption_segment_id: "",
    footnote_source: "",
    footnote_segment_id: "",
    members: [],
    layout: "auto",
    extra: {},
  };
}

function tableBlock(): DocumentBlock {
  return {
    id: "table-1",
    kind: "table",
    page: 4,
    level: 0,
    source:
      "<table><tr><td>Method</td><td>$OR_{20}$ ↓</td></tr><tr><td>Source row</td><td>1.72</td></tr></table>",
    segment_id: "table-1.table",
    asset: "images/table-1.png",
    caption_source: "Table 1: Results",
    caption_segment_id: "table-1.caption",
    footnote_source: "",
    footnote_segment_id: "",
    members: [],
    layout: "auto",
    extra: {},
  };
}

describe("heading blocks", () => {
  it.each([2, 3])("renders semantic H%s with a matching level class", (level) => {
    const block = heading(level);
    const wrapper = mount(PaperBlock, {
      props: {
        block,
        mode: "bilingual",
        paperId: "paper",
        translations: { [block.segment_id]: "中文标题" },
        media: {},
      },
    });
    expect(wrapper.find(`h${level}`).text()).toBe("中文标题");
    expect(wrapper.find(".heading-pair").classes()).toContain(`heading-level-${level}`);
  });
});

describe("table blocks", () => {
  it.each([
    ["bilingual", "Method", "en"],
    ["source", "Method", "en"],
    ["target", "方法", "zh-CN"],
  ] as const)("renders one structured table in %s mode", (mode, expected, language) => {
    const block = tableBlock();
    const wrapper = mount(PaperBlock, {
      props: {
        block,
        mode,
        paperId: "paper",
        translations: {
          [block.segment_id]:
            "<table><tr><td>方法</td><td>$OR_{20}$ ↓</td></tr><tr><td>中文行</td><td>1.72</td></tr></table>",
          [block.caption_segment_id]: "表 1：结果",
        },
        media: { [block.asset]: "media/table-1.png" },
      },
    });

    expect(wrapper.findAll("table")).toHaveLength(1);
    expect(wrapper.find("table").text()).toContain(expected);
    expect(wrapper.findAll(".table-scroll .katex")).toHaveLength(1);
    expect(wrapper.find(".table-scroll").text()).not.toContain("$OR_{20}$");
    expect(wrapper.find(".table-scroll").attributes("lang")).toBe(language);
    expect(wrapper.find(".table-fallback").exists()).toBe(false);
    expect(wrapper.findAll("img")).toHaveLength(0);
  });

  it("keeps both table captions in bilingual mode", () => {
    const block = tableBlock();
    const wrapper = mount(PaperBlock, {
      props: {
        block,
        mode: "bilingual",
        paperId: "paper",
        translations: {
          [block.segment_id]:
            "<table><tr><td>方法</td><td>$OR_{20}$ ↓</td></tr><tr><td>中文行</td><td>1.72</td></tr></table>",
          [block.caption_segment_id]: "表 1：结果",
        },
        media: { [block.asset]: "media/table-1.png" },
      },
    });

    expect(wrapper.find(".table-caption .target").text()).toBe("表 1：结果");
    expect(wrapper.find(".table-caption .source").text()).toBe("Table 1: Results");
  });

  it.each(["bilingual", "target", "source"] as const)(
    "preserves rich table footnotes in %s mode",
    (mode) => {
      const block = {
        ...tableBlock(),
        footnote_source: "Table 2: **Results** on $x^2$ [1].",
        footnote_segment_id: "table-1.footnote",
      };
      const wrapper = mount(PaperBlock, {
        props: {
          block,
          mode,
          paperId: "paper",
          translations: { [block.footnote_segment_id]: "表 2：$x^2$ 的**结果** [1]。" },
          media: {},
        },
      });

      const note = wrapper.find(".figure-note.pair");
      expect(note.find(".target").attributes("lang")).toBe("zh-CN");
      expect(note.find(".target").text()).toContain("表 2：");
      expect(note.find(".target strong").text()).toBe("结果");
      expect(note.find(".source").attributes("lang")).toBe("en");
      expect(note.find(".source").text()).toContain("Table 2:");
      expect(note.find(".source strong").text()).toBe("Results");
      expect(note.findAll(".katex")).toHaveLength(2);
    },
  );
});

it("renders the reviewed caption below a code block", () => {
  const block: DocumentBlock = {
    ...heading(0),
    id: "code-1",
    kind: "code",
    level: 0,
    source: "alloc = vmalloc(size);",
    segment_id: "",
    caption_source: "Fig. 4: Allocation strategy.",
    caption_segment_id: "code-1.caption",
  };
  const wrapper = mount(PaperBlock, {
    props: {
      block,
      mode: "bilingual",
      paperId: "paper",
      translations: { "code-1.caption": "图 4：分配策略。" },
      media: {},
    },
  });
  expect(wrapper.find("pre code").text()).toBe("alloc = vmalloc(size);");
  expect(wrapper.find(".code-caption .target").text()).toBe("图 4：分配策略。");
  expect(wrapper.find(".code-caption .source").text()).toBe("Fig. 4: Allocation strategy.");
});

describe("算法块", () => {
  it("显示对应译文与原文、公式和循环缩进", () => {
    const block: DocumentBlock = {
      ...heading(0),
      id: "algorithm-1",
      kind: "algorithm",
      source: "Algorithm 1\nfor $t = 1, 2$ do\n    Set $Y_t = X_t$\nend for",
      segment_id: "algorithm-1.text",
      caption_source: "Algorithm caption.",
      caption_segment_id: "algorithm-1.caption",
    };
    const wrapper = mount(PaperBlock, {
      props: {
        block,
        mode: "bilingual",
        paperId: "paper",
        translations: {
          [block.segment_id]: "算法 1\n对 $t = 1, 2$ 循环\n    令 $Y_t = X_t$\n结束循环",
          [block.caption_segment_id]: "算法说明。",
        },
        media: {},
      },
    });
    expect(wrapper.find(".algorithm-block").attributes("id")).toBe("algorithm-1");
    expect(wrapper.find(".target.algorithm-text").attributes("lang")).toBe("zh-CN");
    expect(wrapper.find(".target.algorithm-text").text()).toContain("结束循环");
    expect(wrapper.find(".source.algorithm-text").text()).toContain("end for");
    expect(wrapper.findAll(".algorithm-line")).toHaveLength(8);
    expect(wrapper.findAll(".katex")).toHaveLength(4);
    expect(wrapper.find(".algorithm-text .algorithm-line:nth-child(3)").attributes("style"))
      .toContain("padding-inline-start: 4ch");
    expect(wrapper.find(".algorithm-caption .target").text()).toBe("算法说明。");
    expect(wrapper.find("pre, code").exists()).toBe(false);
  });

  it("普通代码中的数学标记继续原样显示", () => {
    const wrapper = mount(PaperBlock, {
      props: {
        block: { ...heading(0), kind: "code", source: "    value = '$x^2$'", segment_id: "" },
        mode: "target",
        paperId: "paper",
        translations: {},
        media: {},
      },
    });
    expect(wrapper.find("pre code").element.textContent).toBe("    value = '$x^2$'");
    expect(wrapper.find(".katex, .algorithm-text").exists()).toBe(false);
  });
});
