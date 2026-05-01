import { describe, expect, it } from "vitest";

import { COMPANY_INDUSTRY_NODES } from "../../src/lib/company-taxonomy-data";
import {
  COMPANY_INDUSTRY_TREE,
  getCompanyScaleOptions,
  getIndustryLabel,
  getIndustryTree,
  resolveIndustrySelection,
} from "../../src/lib/company-taxonomy";

describe("company taxonomy", () => {
  it("exposes the required company scale buckets", () => {
    expect(getCompanyScaleOptions("en-US").map((option) => option.code)).toEqual([
      "1_10",
      "10_50",
      "50_250",
      "250_plus",
    ]);
    expect(getCompanyScaleOptions("en-US").map((option) => option.label)).toEqual([
      "1-10",
      "10-50",
      "50-250",
      "250+",
    ]);
  });

  it("resolves legacy demo aliases into an official NBS breadcrumb", () => {
    const selection = resolveIndustrySelection("software_services", "en-US");

    expect(selection.normalizedCode).toBe("651");
    expect(selection.pathCodes).toEqual(["I", "65", "651"]);
    expect(selection.pathLabels).toEqual([
      "Information transmission, software and IT services",
      "Software and IT services",
      "Software development",
    ]);
  });

  it("resolves configured industry labels by locale", () => {
    const frenchSelection = resolveIndustrySelection("software_services", "fr-FR");

    // 这条用例守住截图里的 Business 选项：存储值仍是稳定 code，
    // 但级联路径必须跟随当前 locale 的配置，而不是把官方中文源标签直接暴露到英文/法文 UI。
    expect(frenchSelection.pathLabels).toEqual([
      "Transmission de l'information, logiciels et services informatiques",
      "Logiciels et services informatiques",
      "Développement logiciel",
    ]);
    expect(getIndustryTree("en-US")[1].label).toBe("Mining");
  });

  it("covers every business taxonomy node in supported locales", () => {
    // activate/company setup 的 business 级联会把整棵行业树直接暴露给用户；
    // 这里逐个 code 守住 en/fr 必须返回本地化 label，避免只翻了热门路径、
    // 其余节点又偷偷回退到官方中文源标签，造成截图里那种半英半中的级联。
    for (const locale of ["en-US", "fr-FR"] as const) {
      for (const node of COMPANY_INDUSTRY_NODES) {
        expect(getIndustryLabel(node.code, locale), `${locale}:${node.code}`).not.toBe(node.label);
      }
    }
  });

  it("includes the official top-level industry tree", () => {
    expect(COMPANY_INDUSTRY_TREE).toHaveLength(20);
    expect(COMPANY_INDUSTRY_TREE[0].code).toBe("A");
  });
});
