import { describe, expect, it } from "vitest";

import { renderAlgorithm, renderEquation, renderRich } from "./rendering";

describe("算法渲染", () => {
  it("保留步骤、空行和缩进，并逐行渲染公式", () => {
    const container = document.createElement("div");
    container.innerHTML = renderAlgorithm([
      "Algorithm 1 Iterative self-training.",
      "for $t = 1, \\ldots, K$ do",
      "    1. Set $Y_t \\leftarrow X_t \\widehat{\\beta}_{t-1}$.",
      "\t\tUpdate $\\widehat{\\beta}_t$.",
      "",
      "end for",
    ].join("\n"));

    const lines = [...container.querySelectorAll<HTMLElement>(".algorithm-line")];
    expect(lines).toHaveLength(6);
    expect(lines[2].style.paddingInlineStart).toBe("4ch");
    expect(lines[3].style.paddingInlineStart).toBe("8ch");
    expect(lines[2].textContent).toMatch(/^1\. Set /);
    expect(lines[4].querySelector("br")).not.toBeNull();
    expect(container.querySelectorAll(".katex")).toHaveLength(3);
    expect(container.querySelector("pre, code, ol, li, h1, .katex-error")).toBeNull();
  });

  it("将算法中的 HTML 保留为文本", () => {
    const container = document.createElement("div");
    container.innerHTML = renderAlgorithm('    Set $x^2$ <img src="x" onerror="alert(1)">');
    expect(container.querySelector("img, [onerror]")).toBeNull();
    expect(container.textContent).toContain('<img src="x" onerror="alert(1)">');
    expect(container.querySelectorAll(".katex")).toHaveLength(1);
  });

  it("按四列制表位计算混合空格与制表符的缩进", () => {
    const container = document.createElement("div");
    container.innerHTML = renderAlgorithm(" \tSet $x$\r\n  \t\tSet $y$");
    const lines = [...container.querySelectorAll<HTMLElement>(".algorithm-line")];
    expect(lines.map((line) => line.style.paddingInlineStart)).toEqual(["4ch", "8ch"]);
  });
});

describe("safe rendering", () => {
  it("renders math without accepting source HTML", () => {
    const output = renderRich("Value is $x^2$. <script>alert(1)</script>");
    expect(output).toContain("katex");
    expect(output).not.toContain("<script>");
  });

  it("renders plain author superscripts and body subscripts", () => {
    const container = document.createElement("div");
    container.innerHTML = renderRich(
      "Yuzhe Liu<sup>†∗</sup>, Zhijie Liu<sup>‡∗</sup>, " +
        "Zhanyong Tang<sup>§⋄✉</sup>; output o<sub>i</sub> and R<sup>&dagger;</sup>.",
    );

    expect([...container.querySelectorAll("sup")].map((node) => node.textContent)).toEqual([
      "†∗",
      "‡∗",
      "§⋄✉",
      "†",
    ]);
    expect(container.querySelector("sub")?.textContent).toBe("i");
    expect(container.textContent).not.toContain("<sup>");
    expect(container.textContent).not.toContain("<sub>");
  });

  it("combines plain superscripts and subscripts with math", () => {
    const container = document.createElement("div");
    container.innerHTML = renderRich("o<sub>i</sub>, $o_i$, and x<sup>$2$</sup>.");

    expect(container.querySelector("sub")?.textContent).toBe("i");
    expect(container.querySelectorAll(".katex")).toHaveLength(2);
    expect(container.querySelector("sup .katex")).not.toBeNull();
    expect(container.querySelector(".katex-error")).toBeNull();
  });

  it("keeps attributed, mismatched, and unrelated HTML as text", () => {
    const container = document.createElement("div");
    const source =
      '<sup onclick="alert(1)">†</sup> <sub style="color:red">i</sub> ' +
      '<sup>x</sub> <sup>unclosed <img src="x" onerror="alert(2)"> ' +
      '<script>alert(3)</script> <sup><img src="x"></sup>';
    container.innerHTML = renderRich(source);

    expect(container.querySelector("sup, sub, img, script, [onclick], [style]")).toBeNull();
    expect(container.textContent?.trim()).toBe(source);
  });

  it("preserves literal tags in inline and fenced code and escaped text", () => {
    const container = document.createElement("div");
    container.innerHTML = renderRich(
      "`<sup>†∗</sup>` and `<sub>i</sub>`\n\n" +
        "```html\n<sup>†∗</sup>\no<sub>i</sub>\n```\n\n" +
        String.raw`\<sup>†</sup> and &lt;sub&gt;i&lt;/sub&gt;` +
        "\n\n<sup>`</sup>`",
    );

    expect(container.querySelector("sup, sub")).toBeNull();
    expect([...container.querySelectorAll("code")].map((node) => node.textContent)).toEqual([
      "<sup>†∗</sup>",
      "<sub>i</sub>",
      "<sup>†∗</sup>\no<sub>i</sub>\n",
      "</sup>",
    ]);
    expect(container.textContent).toContain("<sup>†</sup> and <sub>i</sub>");
  });

  it("renders display equations", () => {
    expect(renderEquation(String.raw`E=mc^2\tag{1}`)).toContain("katex-display");
  });

  it("normalizes legacy bold-italic commands in the RouterNet inline formula", () => {
    const output = renderRich(
      String.raw`Each segment is a sub-path $S^{o} \xrightarrow[U]{\textbf { \em F }} S \xrightarrow[R]{\textbf { \em F }_{\mathrm{next}}} S^{o}_{\mathrm{next}}$.`,
    );
    expect(output).toContain("boldsymbol");
    expect(output).not.toContain(String.raw`\em`);
    expect(output).not.toContain("katex-error");
    expect(output).not.toContain("color:#cc0000");
  });

  it("normalizes legacy emphasis in display and nested formulas", () => {
    const display = renderEquation(String.raw`{\em F}_{\mathrm{next}}`);
    const nested = renderRich(String.raw`Nested: $\textbf{\em A_{\textbf{\em B}}}$.`);
    expect(display).toContain("mathit");
    expect(display).not.toContain(String.raw`\em`);
    expect(display).not.toContain("katex-error");
    expect(nested.match(/boldsymbol/g)?.length).toBeGreaterThanOrEqual(2);
    expect(nested).not.toContain(String.raw`\em`);
    expect(nested).not.toContain("katex-error");
  });

  it("does not rewrite longer commands that begin with em", () => {
    const output = renderRich(String.raw`Commands: $ {\emph{word}}$ and $ {\emptyset}$.`);
    expect(output).toContain("textit");
    expect(output).toContain("∅");
    expect(output).not.toContain("katex-error");
  });

  it("leaves malformed legacy groups to the existing KaTeX error policy", () => {
    const output = renderRich(String.raw`Broken: $\textbf{\em F$.`);
    expect(output).toContain("katex-error");
  });

  it("renders math inside sanitized table text nodes", () => {
    const output = renderRich(
      String.raw`<table><tr><th>Plain</th><th>$OR_{20}$ ↓</th><th>\(OR_{40}\)</th><th>$\textbf{\em F}$</th></tr></table>`,
      true,
    );
    const container = document.createElement("div");
    container.innerHTML = output;

    expect(container.querySelectorAll("table .katex")).toHaveLength(3);
    expect(container.textContent).toContain("Plain");
    expect(container.textContent).toContain("↓");
    expect(container.textContent).not.toContain("$OR_{20}$");
    expect(output).not.toContain(String.raw`\em`);
    expect(output).not.toContain("katex-error");
  });

  it("keeps the strict table allowlist while adding KaTeX", () => {
    const output = renderRich(
      '<table onclick="alert(1)"><tr><td rowspan="2" colspan="3" onmouseover="alert(2)">$x^2$<script>alert(3)</script><img src="x" onerror="alert(4)"></td><td><a href="https://example.com">link</a></td></tr></table>',
      true,
    );
    const container = document.createElement("div");
    container.innerHTML = output;
    const cell = container.querySelector("td");

    expect(container.querySelectorAll("table .katex")).toHaveLength(1);
    expect(cell?.getAttribute("rowspan")).toBe("2");
    expect(cell?.getAttribute("colspan")).toBe("3");
    expect(container.querySelector("script, img, a")).toBeNull();
    expect(output).not.toContain("onclick");
    expect(output).not.toContain("onmouseover");
    expect(output).not.toContain("onerror");
  });
});
