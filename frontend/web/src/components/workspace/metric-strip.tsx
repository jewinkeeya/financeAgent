type Metric = {
  label: string;
  value: string;
  detail: string;
};

type MetricStripProps = {
  metrics: Metric[];
};

export function MetricStrip({ metrics }: MetricStripProps) {
  return (
    <section className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
      {metrics.map((metric) => (
        <div
          className="rounded-[8px] border border-white/90 bg-white/[0.92] p-4 shadow-[0_16px_36px_rgba(56,86,151,0.09)]"
          key={metric.label}
        >
          <p className="text-xs font-extrabold text-[color:var(--muted)]">{metric.label}</p>
          <p className="mt-2 text-2xl font-extrabold tracking-normal text-[color:var(--ink)]">{metric.value}</p>
          <p className="mt-2 text-xs font-semibold leading-5 text-[color:var(--muted)]">{metric.detail}</p>
        </div>
      ))}
    </section>
  );
}
