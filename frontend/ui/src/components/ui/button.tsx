import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../../lib/utils";

// AI 编辑注释：共享 Button 只保留少量、语义清晰的视觉变体，
// 让页面通过“主动作 / 工具动作 / 区间芯片”这些公共语言复用同一套按钮系统，
// 而不是每个页面再写一套局部颜色、阴影和边框逻辑。
const buttonVariants = cva(
  "appearance-none inline-flex min-h-11 items-center justify-center gap-2 whitespace-nowrap rounded-control text-sm font-extrabold transition-all outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent)] focus-visible:ring-offset-2 focus-visible:ring-offset-page disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default:
          "border border-brand-end bg-gradient-to-r from-brand-start to-brand-end text-white shadow-brand hover:-translate-y-px hover:border-brand-start hover:from-brand-end hover:to-brand-start",
        outline: "border border-line bg-panel text-ink shadow-sm hover:border-accent hover:bg-surface",
        ghost: "text-ink hover:bg-surface",
        inverse: "border border-white/75 text-white hover:bg-white/10",
        toolbar:
          "rounded-full border border-[#e8dfd1] bg-[#f6f2e9] text-[#5f5447] shadow-none hover:border-[#d8cebe] hover:bg-[#fbf8f1] hover:text-[color:var(--ink)]",
        toolbarAction:
          "rounded-[8px] border border-[#d9d1c4] bg-white text-[color:var(--ink)] shadow-none hover:border-[#c8beae] hover:bg-[#fbf8f1]",
        toolbarActive:
          "rounded-full border border-[#171717] bg-[#171717] text-white shadow-none hover:border-[#171717] hover:bg-[#252525]",
      },
      size: {
        default: "px-4 py-2",
        sm: "min-h-9 px-3",
        lg: "min-h-12 px-5",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

type ButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean;
  };

function Button({ className, style, variant, size, asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  const resolvedVariant = variant ?? "default";
  const resolvedStyle =
    resolvedVariant === "default"
      ? {
          // AI 编辑注释：品牌主按钮和激活态按钮都不能退化成“白底白字”。
          // 这里把品牌主按钮的实心底色作为共享 fallback 注入到组件本体里，
          // 即使渐变类或浏览器默认外观出现异常，主 CTA 仍保持可见且可点击。
          backgroundColor: "var(--brand-end)",
          borderColor: "var(--brand-end)",
          ...style,
        }
      : resolvedVariant === "toolbarActive"
        ? {
            // AI 编辑注释：交易页的时间激活态改成接近参考图的深色实心胶囊，
            // 避免继续沿用品牌蓝色，让顶部工具条回到更克制、可扫描的账务工作台风格。
            backgroundColor: "#171717",
            borderColor: "#171717",
            ...style,
          }
      : style;

  // AI 编辑注释：共享 Button 只负责视觉语言和交互反馈，
  // 页面级宽度、排布和间距继续由调用方控制，避免共享层重新耦合具体页面布局。
  return (
    <Comp
      className={cn(buttonVariants({ variant: resolvedVariant, size, className }))}
      data-slot="button"
      style={resolvedStyle}
      {...props}
    />
  );
}

export { Button, buttonVariants };
