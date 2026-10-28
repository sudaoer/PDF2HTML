import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App.vue";
import type { ShelfPaper } from "./types";

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    headers: { "Content-Type": "application/json" },
    status: 200,
  });
}

function shelfPaper(paper_id: string, fields: Partial<ShelfPaper> = {}): ShelfPaper {
  return {
    paper_id,
    job_id: "job",
    title: paper_id,
    title_zh: "",
    creators: [],
    date: "",
    publication: "",
    doi: "",
    url: "",
    abstract: "",
    tags: [],
    href: `/papers/${paper_id}/`,
    bundle_revision: "sha256:test",
    added_at: null,
    ...fields,
  };
}

const sortablePapers = [
  shelfPaper("e", { title_zh: "Bravo" }),
  shelfPaper("d", { title: "Delta", date: "2024", added_at: "2026-10-02T00:00:00Z" }),
  shelfPaper("c", { title_zh: "Alpha" }),
  shelfPaper("b", { title_zh: "Echo", date: "2024", added_at: "2026-10-02T00:00:00Z" }),
  shelfPaper("a", { title_zh: "Bravo", date: "2025", added_at: "2026-10-01T00:00:00Z" }),
];

function shelfPayload(papers: ShelfPaper[]) {
  return { schema_version: 1, library_revision: "sha256:test", papers, errors: [] };
}

beforeEach(() => {
  window.localStorage?.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("application routes", () => {
  it("renders shelf values as text", async () => {
    history.pushState({}, "", "/");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          schema_version: 1,
          library_revision: "sha256:test",
          papers: [
            {
              paper_id: "safe-paper",
              job_id: "job",
              title: '<img src=x onerror="alert(1)">',
              title_zh: "安全标题",
              creators: ["Alice"],
              date: "2026",
              publication: "Journal",
              doi: "",
              url: "",
              abstract: "",
              tags: [],
              href: "/papers/safe-paper/",
              bundle_revision: "sha256:test",
              added_at: null,
            },
          ],
          errors: [],
        }),
      ),
    );
    const wrapper = mount(App);
    await flushPromises();
    expect(wrapper.text()).toContain("安全标题");
    expect(wrapper.text()).toContain("<img src=x");
    expect(wrapper.find(".paper-card img").exists()).toBe(false);
  });

  it.each([
    ["added-desc", ["b", "d", "a", "c", "e"]],
    ["added-asc", ["a", "b", "d", "c", "e"]],
    ["date-desc", ["a", "b", "d", "c", "e"]],
    ["date-asc", ["b", "d", "a", "c", "e"]],
    ["title-asc", ["c", "a", "e", "d", "b"]],
    ["title-desc", ["b", "d", "a", "e", "c"]],
  ])("书架按 %s 排序，同值稳定且缺失时间置末", async (sort, expected) => {
    history.pushState({}, "", "/");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(shelfPayload(sortablePapers))));
    const wrapper = mount(App);
    await flushPromises();
    const select = wrapper.find(".shelf-sort select");
    expect((select.element as HTMLSelectElement).value).toBe("added-desc");
    await select.setValue(sort);
    expect(wrapper.findAll(".paper-card h2 a").map((link) => link.attributes("href"))).toEqual(
      (expected as string[]).map((id) => `/papers/${id}/`),
    );
    if (sort === "title-asc") {
      expect(wrapper.findAll(".paper-card h2 a").map((link) => link.text())).toEqual([
        "Alpha", "Bravo", "Bravo", "Delta", "Echo",
      ]);
    }
    wrapper.unmount();
  });

  it("显示标题使用中文排序规则", async () => {
    history.pushState({}, "", "/");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(shelfPayload([
      shelfPaper("a", { title: "A", title_zh: "甲" }),
      shelfPaper("b", { title: "B", title_zh: "乙" }),
      shelfPaper("c", { title: "C", title_zh: "丙" }),
    ]))));
    const wrapper = mount(App);
    await flushPromises();
    await wrapper.find(".shelf-sort select").setValue("title-asc");
    expect(wrapper.findAll(".paper-card h2 a").map((link) => link.text())).toEqual(["丙", "甲", "乙"]);
    wrapper.unmount();
  });

  it("搜索过滤后的卡片应用排序，命中条目保持相关性顺序", async () => {
    history.pushState({}, "", "/");
    const results = ["a", "b"].map((paper_id, index) => ({
      paper_id,
      bundle_revision: "sha256:test",
      kind: "paragraph",
      block_id: `${paper_id}-body`,
      segment_id: `${paper_id}.text`,
      page: 1,
      title: paper_id,
      title_zh: `命中 ${paper_id}`,
      source_excerpt: "text",
      target_excerpt: "内容",
      score: 2 - index,
    }));
    vi.stubGlobal("fetch", vi.fn().mockImplementation((input: string) => Promise.resolve(
      jsonResponse(input.startsWith("/api/search")
        ? { query: "内容", library_revision: "sha256:test", results }
        : shelfPayload(sortablePapers)),
    )));
    const wrapper = mount(App);
    await flushPromises();
    await wrapper.find("input[type='search']").setValue("内容");
    await flushPromises();
    const cards = () => wrapper.findAll(".paper-card h2 a").map((link) => link.attributes("href"));
    expect(cards()).toEqual(["/papers/b/", "/papers/a/"]);
    await wrapper.find(".shelf-sort select").setValue("added-asc");
    expect(cards()).toEqual(["/papers/a/", "/papers/b/"]);
    expect(wrapper.findAll(".search-hit h2 a").map((link) => link.text())).toEqual(["命中 a", "命中 b"]);
    await wrapper.find("input[type='search']").setValue("");
    await flushPromises();
    expect(cards()).toEqual(["/papers/a/", "/papers/b/", "/papers/d/", "/papers/c/", "/papers/e/"]);
    wrapper.unmount();
  });

  it("loads a paper and switches language mode", async () => {
    history.pushState({}, "", "/papers/safe-paper/");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          schema_version: 1,
          bundle_revision: "sha256:test",
          paper_id: "safe-paper",
          job_id: "job",
          media: [],
          translations: [
            { id: "meta.title", source_hash: "a", target: "中文标题" },
            { id: "b1.text", source_hash: "b", target: "中文正文" },
            { id: "note.text", source_hash: "c", target: "贡献相同。机构 $^{2}$" },
          ],
          document: {
            job_id: "job",
            metadata: {
              title: "English title",
              creators: ["Alice"],
              date: "2026",
              publication: "Journal",
              doi: "",
              url: "",
              abstract: "",
              tags: [],
            },
            segments: [],
            front_matter_notes: [
              {
                id: "note",
                kind: "author_note",
                marker: "1",
                page: 0,
                source: "Equal contribution. Institute $^{2}$",
                segment_id: "note.text",
                url: "",
              },
            ],
            endnotes: [],
            blocks: [
              {
                id: "b1",
                kind: "paragraph",
                page: 0,
                level: 0,
                source: "English body",
                segment_id: "b1.text",
                asset: "",
                caption_source: "",
                caption_segment_id: "",
                footnote_source: "",
                footnote_segment_id: "",
                members: [],
                layout: "auto",
                extra: {},
              },
            ],
          },
        }),
      ),
    );
    const wrapper = mount(App);
    await flushPromises();
    expect(wrapper.text()).toContain("中文正文");
    expect(wrapper.find(".paper-front-notes .target sup").text()).toBe("1");
    expect(wrapper.find(".paper-front-notes .target").text()).toContain("1贡献相同。机构");
    expect(wrapper.find(".paper-front-notes .source").text()).toContain("1Equal contribution. Institute");
    expect(wrapper.findAll(".paper-front-notes .katex")).toHaveLength(2);
    expect(document.title).toContain("中文标题 · English title");
    const chinese = wrapper.findAll("button").find((button) => button.text() === "中文");
    await chinese?.trigger("click");
    expect(wrapper.find(".paper-page").classes()).toContain("mode-target");
  });

  it("keeps front matter out of the ordered hierarchical table of contents", async () => {
    history.pushState({}, "", "/papers/outline-paper/");
    const block = (id: string, source: string, level: number, role = "") => ({
      id,
      kind: "heading",
      page: 0,
      level,
      source,
      segment_id: role ? "" : `${id}.text`,
      asset: "",
      caption_source: "",
      caption_segment_id: "",
      footnote_source: "",
      footnote_segment_id: "",
      members: [],
      layout: "auto",
      extra: role ? { front_matter_role: role } : {},
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          schema_version: 1,
          bundle_revision: "sha256:outline",
          paper_id: "outline-paper",
          job_id: "job",
          media: [],
          translations: [
            { id: "meta.title", source_hash: "a", target: "论文标题" },
            { id: "section.text", source_hash: "b", target: "主节" },
            { id: "subsection.text", source_hash: "c", target: "子节" },
          ],
          document: {
            job_id: "job",
            metadata: {
              title: "Paper title",
              creators: [],
              date: "",
              publication: "",
              doi: "",
              url: "",
              abstract: "",
              tags: [],
            },
            segments: [],
            front_matter_notes: [],
            endnotes: [],
            blocks: [
              block("source-title", "Paper title", 1, "document_title"),
              block("section", "Section", 2),
              block("subsection", "Subsection", 3),
            ],
          },
        }),
      ),
    );
    const wrapper = mount(App);
    await flushPromises();
    const entries = wrapper.findAll(".toc-panel a");
    expect(entries).toHaveLength(2);
    expect(entries.map((entry) => entry.classes())).toEqual([
      ["toc-level-2"],
      ["toc-level-3"],
    ]);
    expect(entries.map((entry) => entry.text())).toEqual(["主节Section", "子节Subsection"]);
    expect(wrapper.find(".paper-body h2").text()).toBe("主节");
    expect(wrapper.find(".paper-body h3").text()).toBe("子节");
  });

  it("keeps grouped keywords visible without adding them to the table of contents", async () => {
    history.pushState({}, "", "/papers/keyword-paper/");
    const block = (
      id: string,
      kind: string,
      source: string,
      level: number,
      role = "",
    ) => ({
      id,
      kind,
      page: 0,
      level,
      source,
      segment_id: role === "document_title" || role.startsWith("abstract_") ? "" : `${id}.text`,
      asset: "",
      caption_source: "",
      caption_segment_id: "",
      footnote_source: "",
      footnote_segment_id: "",
      members: [],
      layout: "auto",
      extra: role ? { front_matter_role: role } : {},
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          schema_version: 1,
          bundle_revision: "sha256:keywords",
          paper_id: "keyword-paper",
          job_id: "job",
          media: [],
          translations: [
            { id: "meta.title", source_hash: "a", target: "论文标题" },
            { id: "meta.abstract", source_hash: "b", target: "中文摘要" },
            {
              id: "keywords.text",
              source_hash: "c",
              target: "关键词：医学影像；标志点检测",
            },
            { id: "introduction.text", source_hash: "d", target: "1. 引言" },
          ],
          document: {
            job_id: "job",
            metadata: {
              title: "Keyword paper",
              creators: [],
              date: "",
              publication: "",
              doi: "",
              url: "",
              abstract: "English abstract",
              tags: [],
            },
            segments: [],
            front_matter_notes: [],
            endnotes: [],
            blocks: [
              block("source-title", "heading", "Keyword paper", 1, "document_title"),
              block("article-info", "heading", "ARTICLE INFO", 2),
              block(
                "keywords",
                "paragraph",
                "Keywords: Medical imaging; Landmark detection",
                0,
                "keywords",
              ),
              block("abstract-heading", "heading", "ABSTRACT", 2, "abstract_heading"),
              block("abstract-body", "paragraph", "English abstract", 0, "abstract_body"),
              block("introduction", "heading", "1. Introduction", 2),
            ],
          },
        }),
      ),
    );
    const wrapper = mount(App);
    await flushPromises();
    const keyword = wrapper.find(".paper-body #keywords");
    expect(keyword.exists()).toBe(true);
    expect(keyword.find(".target").text()).toBe("关键词：医学影像；标志点检测");
    expect(keyword.find(".source").text()).toBe("Keywords: Medical imaging; Landmark detection");
    expect(wrapper.findAll(".paper-body #keywords")).toHaveLength(1);
    expect(wrapper.findAll(".toc-panel a").map((entry) => entry.text())).toEqual([
      "1. 引言1. Introduction",
    ]);
    expect(wrapper.text()).not.toContain("ARTICLE INFO");
  });

  it.each(["Introduction", "1. Introduction"])(
    "保留 %s 前的独立章节并去除重复摘要",
    async (introduction) => {
      history.pushState({}, "", "/papers/context-paper/");
      const block = (id: string, kind: string, source: string, level = 0, role = "") => ({
        id, kind, source, level, page: 0, segment_id: "", asset: "",
        caption_source: "", caption_segment_id: "", footnote_source: "",
        footnote_segment_id: "", members: [], layout: "auto",
        extra: role ? { front_matter_role: role } : {},
      });
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
        schema_version: 1, bundle_revision: "sha256:context", paper_id: "context-paper",
        job_id: "job", media: [],
        translations: [{ id: "meta.abstract", source_hash: "a", target: "摘要内容。" }],
        document: {
          job_id: "job",
          metadata: {
            title: "Context paper", creators: [], date: "", publication: "", doi: "",
            url: "", abstract: "Summary text.", tags: [],
          },
          segments: [], front_matter_notes: [], endnotes: [],
          blocks: [
            block("title", "heading", "Context paper", 1, "document_title"),
            block("article-info", "heading", "ARTICLE INFO", 2),
            block("summary", "heading", "Summary", 2),
            block("summary-text", "paragraph", "Summary text."),
            block("context", "heading", "Research in context", 2),
            block("evidence", "heading", "Evidence before this study", 3),
            block("evidence-text", "paragraph", "Prior evidence."),
            block("value", "heading", "Added value of this study", 3),
            block("value-text", "paragraph", "New contribution."),
            block("implications", "heading", "Implications of all the available evidence", 3),
            block("implications-text", "paragraph", "Clinical implications."),
            block("intro", "heading", introduction, 2),
          ],
        },
      })));
      const wrapper = mount(App);
      await flushPromises();

      for (const id of [
        "context", "evidence", "evidence-text", "value", "value-text",
        "implications", "implications-text", "intro",
      ]) {
        expect(wrapper.find(`.paper-body #${id}`).exists()).toBe(true);
      }
      for (const id of ["title", "article-info", "summary", "summary-text"]) {
        expect(wrapper.find(`.paper-body #${id}`).exists()).toBe(false);
      }
      expect(wrapper.findAll(".toc-panel a").map((entry) => entry.attributes("href"))).toEqual([
        "#context", "#evidence", "#value", "#implications", "#intro",
      ]);
      expect(wrapper.findAll(".abstract .source").map((entry) => entry.text())).toEqual([
        "AbstractSummary text.",
      ]);
    },
  );

  it.each(["Introduction", "1. Introduction"])(
    "保留 %s 前的图表与计算内容，同时去除重复前言文本",
    async (introduction) => {
      history.pushState({}, "", "/papers/opening-content/");
      const block = (id: string, kind: string, source = "", level = 0) => ({
        id, kind, source, level, page: 0, segment_id: "", asset: "",
        caption_source: "", caption_segment_id: "", footnote_source: "",
        footnote_segment_id: "", members: [], layout: "auto", extra: {},
      });
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
        schema_version: 1, bundle_revision: "sha256:opening", paper_id: "opening-content",
        job_id: "job", media: [],
        translations: [{ id: "meta.abstract", source_hash: "a", target: "摘要内容。" }],
        document: {
          job_id: "job",
          metadata: {
            title: "Opening figure paper", creators: [], date: "", publication: "", doi: "",
            url: "", abstract: "Summary text.", tags: [],
          },
          segments: [], front_matter_notes: [], endnotes: [],
          blocks: [
            block("authors", "paragraph", "Author names."),
            block("duplicate", "paragraph", "Summary text."),
            { ...block("opening-figure", "figure"), asset: "figure.png", caption_source: "Figure 1" },
            block("opening-table", "table", "<table><tr><td>Result</td></tr></table>"),
            block("opening-equation", "equation", "x = 1"),
            block("opening-algorithm", "algorithm", "Return x"),
            block("intro", "heading", introduction, 2),
          ],
        },
      })));
      const wrapper = mount(App);
      await flushPromises();
      for (const id of [
        "opening-figure", "opening-table", "opening-equation", "opening-algorithm", "intro",
      ]) {
        expect(wrapper.find(`.paper-body #${id}`).exists()).toBe(true);
      }
      for (const id of ["authors", "duplicate"]) {
        expect(wrapper.find(`.paper-body #${id}`).exists()).toBe(false);
      }
      expect(wrapper.findAll("h1")).toHaveLength(1);
    },
  );

  it.each([
    { marker: "heading", matches: true },
    { marker: "heading", matches: false },
    { marker: "paragraph", matches: true },
    { marker: "paragraph", matches: false },
    { marker: "none", matches: false },
  ])("仅对归一化相同的显式PDF摘要去重：$marker/$matches", async ({ marker, matches }) => {
    history.pushState({}, "", "/papers/abstract-versions/");
    const paragraphs = [
      "Pseudo-labels are confident predictions made on unlabeled target data by a classifier trained on labeled source data.",
      "Our key insight is that pseudo-labels are naturally imbalanced due to intrinsic data similarity, even when a model is trained on balanced source data and evaluated on balanced target data.",
      "Validated by extensive experimentation, our simple debiased learning delivers significant accuracy gains over the state-of-the-art on ImageNet-1K: 26% for semi-supervised learning with 0.2% annotations and 9% for zero-shot learning.",
    ];
    const abstract = matches
      ? `<p>${paragraphs.map((text) => text.toUpperCase()).join(" &nbsp; ").replaceAll("-", " ")}</p>`
      : "We propose DebiasMatch. DebiasMatch significantly outperforms previous state-of-the-arts by more than 26% and 10.5% on semi-supervised learning and zero-shot learning tasks respectively.";
    const block = (id: string, kind: string, source: string, level = 0, role = "") => ({
      id, kind, source, level, page: 0, segment_id: "", asset: "",
      caption_source: "", caption_segment_id: "", footnote_source: "",
      footnote_segment_id: "", members: [], layout: "auto",
      extra: role ? { front_matter_role: role } : {},
    });
    const blocks = [block("authors", "paragraph", "Author names.")];
    if (marker === "heading") {
      blocks.push(block("pdf-abstract", "heading", "Abstract", 2, "abstract_heading"));
    }
    paragraphs.forEach((text, index) => blocks.push(block(
      `b000${index + 4}`, "paragraph",
      `${marker === "paragraph" && index === 0 ? "Abstract: " : ""}${text}`,
    )));
    blocks.push(block("intro", "heading", "1. Introduction", 2));
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      schema_version: 1, bundle_revision: "sha256:abstract", paper_id: "abstract-versions",
      job_id: "job", media: [],
      translations: [{ id: "meta.abstract", source_hash: "a", target: "元数据摘要译文。" }],
      document: {
        job_id: "job",
        metadata: {
          title: "Debiased Learning", creators: [], date: "", publication: "", doi: "",
          url: "", abstract, tags: [],
        },
        segments: [], front_matter_notes: [], endnotes: [], blocks,
      },
    })));
    const wrapper = mount(App);
    await flushPromises();
    const retained = !matches && marker !== "none";
    for (const id of ["b0004", "b0005", "b0006"]) {
      expect(wrapper.find(`.paper-body #${id}`).exists()).toBe(retained);
    }
    if (marker === "heading") {
      expect(wrapper.find(".paper-body #pdf-abstract").exists()).toBe(retained);
    }
    expect(wrapper.find(".paper-body #authors").exists()).toBe(false);
    expect(wrapper.find(".paper-body #intro").exists()).toBe(true);
  });

  it("renders HTTP search excerpts without interpreting markup", async () => {
    history.pushState({}, "", "/");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string) => {
        if (input.startsWith("/api/search")) {
          return Promise.resolve(
            jsonResponse({
              query: "route",
              library_revision: "sha256:test",
              results: [
                {
                  paper_id: "safe-paper",
                  bundle_revision: "sha256:test",
                  kind: "paragraph",
                  block_id: "b1",
                  segment_id: "b1.text",
                  page: 2,
                  title: "English title",
                  title_zh: "中文标题",
                  source_excerpt: "<img src=x onerror=alert(1)>",
                  target_excerpt: "安全摘要",
                  score: 1,
                },
              ],
            }),
          );
        }
        return Promise.resolve(
          jsonResponse({
            schema_version: 1,
            library_revision: "sha256:test",
            papers: [],
            errors: [],
          }),
        );
      }),
    );
    const wrapper = mount(App);
    await flushPromises();
    await wrapper.find("input[type='search']").setValue("route");
    await flushPromises();
    expect(wrapper.find(".search-hit").text()).toContain("<img src=x");
    expect(wrapper.find(".search-hit img").exists()).toBe(false);
  });
});
