const ACTIVATION_LOCATOR_STORAGE_KEY = "keeya_activation_locator";

export type ActivationLocator = {
  type: "invite_code" | "magic_link_token";
  value: string;
};

export function storeActivationLocator(locator: ActivationLocator) {
  if (typeof window === "undefined") {
    return;
  }

  window.sessionStorage.setItem(ACTIVATION_LOCATOR_STORAGE_KEY, JSON.stringify(locator));
}

export function readActivationLocator(): ActivationLocator | null {
  if (typeof window === "undefined") {
    return null;
  }

  const raw = window.sessionStorage.getItem(ACTIVATION_LOCATOR_STORAGE_KEY);
  if (!raw) {
    return null;
  }

  try {
    const parsed = JSON.parse(raw) as ActivationLocator;
    if (
      (parsed.type === "invite_code" || parsed.type === "magic_link_token") &&
      typeof parsed.value === "string" &&
      parsed.value.trim()
    ) {
      return parsed;
    }
  } catch {
    return null;
  }

  return null;
}

export function clearActivationLocator() {
  if (typeof window === "undefined") {
    return;
  }

  window.sessionStorage.removeItem(ACTIVATION_LOCATOR_STORAGE_KEY);
}

export function hasActivationLocator() {
  return readActivationLocator() !== null;
}
