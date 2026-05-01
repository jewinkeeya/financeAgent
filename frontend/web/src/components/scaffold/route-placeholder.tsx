import { Link } from "react-router-dom";
import { Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle } from "@keeya/ui";

import { useTranslations } from "@/i18n/i18n-provider";
import { getLocalizedScaffoldRouteCopy } from "@/lib/scaffold-route-copy";
import type { ScaffoldRoute } from "../../lib/scaffold-routes";

type RoutePlaceholderProps = {
  route: ScaffoldRoute;
  objectId?: string;
};

export function RoutePlaceholder({ route, objectId }: RoutePlaceholderProps) {
  // Placeholder 是未实现路由的统一兜底页，不能因为“只是占位”绕开 i18n。
  // 将固定说明和字段标签收拢到 routes namespace，后续补正式页面时仍沿用同一入口。
  const t = useTranslations("routes");
  const routeCopy = getLocalizedScaffoldRouteCopy(route, t);

  return (
    <main className="min-h-screen bg-[color:var(--page)] px-5 py-8 text-[color:var(--ink)] sm:px-8 lg:px-12">
      <section className="mx-auto flex min-h-[calc(100vh-4rem)] w-full max-w-5xl flex-col justify-center gap-6">
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <Badge>{routeCopy.eyebrow}</Badge>
            <Badge variant="default">{t(`surfaces.${route.surface}`)}</Badge>
          </div>
          <div className="space-y-3">
            <h1 className="text-4xl font-semibold tracking-normal sm:text-5xl">{routeCopy.title}</h1>
            <p className="max-w-2xl text-base leading-7 text-[color:var(--muted)] sm:text-lg">
              {routeCopy.description}
            </p>
          </div>
        </div>

        <Card>
          <CardHeader>
            <CardTitle>{t("placeholder.routeSkeleton")}</CardTitle>
            <CardDescription>
              {t("placeholder.businessSafe")}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-4 text-sm text-[color:var(--muted)] sm:grid-cols-2">
              <div>
                <dt className="font-semibold text-[color:var(--ink)]">{t("placeholder.route")}</dt>
                <dd>{route.path}</dd>
              </div>
              <div>
                <dt className="font-semibold text-[color:var(--ink)]">{t("placeholder.nextStep")}</dt>
                <dd>{routeCopy.primaryAction}</dd>
              </div>
              {objectId ? (
                <div>
                  <dt className="font-semibold text-[color:var(--ink)]">{t("placeholder.objectId")}</dt>
                  <dd>{objectId}</dd>
                </div>
              ) : null}
            </dl>
          </CardContent>
        </Card>

        <div>
          <Button asChild variant="outline">
            <Link to="/">{t("placeholder.backToIndex")}</Link>
          </Button>
        </div>
      </section>
    </main>
  );
}
