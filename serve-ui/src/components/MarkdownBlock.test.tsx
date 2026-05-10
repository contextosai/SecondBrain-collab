import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MarkdownBlock } from "./MarkdownBlock";

describe("MarkdownBlock", () => {
  it("renders safe markdown links and images", () => {
    const { container } = render(
      <MarkdownBlock content={'[Docs](/docs-site/) ![Logo](/secondbrain-logo-256.png "Mark")'} />,
    );

    const link = screen.getByRole("link", { name: "Docs" });
    expect(link.getAttribute("href")).toBe("/docs-site/");
    const image = container.querySelector("img");
    expect(image?.getAttribute("src")).toBe("/secondbrain-logo-256.png");
    expect(image?.getAttribute("alt")).toBe("Logo");
    expect(image?.getAttribute("title")).toBe("Mark");
  });

  it("escapes raw HTML and strips unsafe markdown URLs", () => {
    const { container } = render(
      <MarkdownBlock
        content={'<script>alert(1)</script> [click](javascript:alert(1)) ![x](data:image/svg+xml,<svg></svg>)'}
      />,
    );

    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
    expect(container.textContent).toContain("click");
    expect(container.textContent).toContain("x");
  });
});
