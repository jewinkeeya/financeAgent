import { describe, expect, it } from "vitest";

import { getInitialAvatarDescriptor } from "../../../src/components/workspace/initial-avatar";

describe("initial avatar", () => {
  it("uses the first letter of the user name", () => {
    expect(getInitialAvatarDescriptor("Admin User").initial).toBe("A");
    expect(getInitialAvatarDescriptor(" Camille Bernard ").initial).toBe("C");
  });

  it("keeps the color stable per initial and different for different initials", () => {
    const alice = getInitialAvatarDescriptor("Alice");
    const anotherAlice = getInitialAvatarDescriptor("Alice Cooper");
    const bob = getInitialAvatarDescriptor("Bob");

    expect(alice.style.backgroundImage).toBe(anotherAlice.style.backgroundImage);
    expect(alice.style.backgroundImage).not.toBe(bob.style.backgroundImage);
  });

  it("falls back safely when the name is empty", () => {
    expect(getInitialAvatarDescriptor(" ").initial).toBe("?");
  });
});
