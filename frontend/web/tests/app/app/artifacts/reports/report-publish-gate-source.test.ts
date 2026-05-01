import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("reports strict statutory publish gate source", () => {
  it("keeps the reports list read-only without finalized generation controls", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/reports/page.tsx");

    expect(pageSource).not.toContain("buildFinalizedReportRequest");
    expect(pageSource).not.toContain("generateReportArtifact");
    expect(pageSource).not.toContain("isReportPublishGateError");
    expect(pageSource).not.toContain("publishGate.blockingTitle");
  });

  it("renders owner-review checklist states without finalize bypass controls", () => {
    const detailSource = readFileSync(
      `${projectRoot}src/app/app/artifacts/reports/[id]/page.tsx`,
      "utf8",
    );

    expect(detailSource).toContain("fetchReportOwnerReviewChecklist");
    expect(detailSource).toContain("ownerReview.pendingReview");
    expect(detailSource).toContain("ownerReview.reviewPassed");
    expect(detailSource).toContain("ownerReview.markedUndeliverable");
    expect(detailSource).not.toContain("bypassFinalize");
  });
});
