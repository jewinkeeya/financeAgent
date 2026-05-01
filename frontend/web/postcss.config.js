import autoprefixer from "autoprefixer";
import tailwindcss from "tailwindcss";

const COPILOTKIT_V2_CSS = /@copilotkit[\\/]react-core[\\/]dist[\\/]v2[\\/]index\.css$/;
const COPILOTKIT_LAYERS = new Set(["base", "components", "properties", "theme", "utilities"]);

const stripCopilotKitTailwindLayers = {
  postcssPlugin: "strip-copilotkit-tailwind-layers",
  Once(root) {
    const filePath = root.source?.input.file ?? "";

    if (!COPILOTKIT_V2_CSS.test(filePath)) {
      return;
    }

    root.walkAtRules("layer", (rule) => {
      if (!COPILOTKIT_LAYERS.has(rule.params)) {
        return;
      }

      if (rule.nodes?.length) {
        rule.replaceWith(...rule.nodes);
        return;
      }

      rule.remove();
    });
  },
};

const config = {
  plugins: [stripCopilotKitTailwindLayers, tailwindcss(), autoprefixer()],
};

export default config;
