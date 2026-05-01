import type { ReportSectionCard } from "@/lib/reports-display";
import { formatMinorCurrency, formatReportLabel } from "@/lib/reports-display";

type ReportSectionTableProps = {
  card: ReportSectionCard;
  locale: string;
  rowLabel: string;
  rowSnapshotLabel?: string;
};

export function ReportSectionTable({ card, locale, rowLabel, rowSnapshotLabel }: ReportSectionTableProps) {
  return (
    <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[color:var(--line)] px-5 py-4">
        <h2 className="text-sm font-extrabold text-[color:var(--ink)]">{card.title}</h2>
        {rowSnapshotLabel ? (
          <span className="text-xs font-semibold text-[color:var(--muted)]">{rowSnapshotLabel}</span>
        ) : null}
      </div>
      <div className="overflow-x-auto">
        <table className="min-w-full divide-y divide-[color:var(--line)] text-sm">
          <thead className="bg-[color:var(--surface)] text-left text-xs uppercase text-[color:var(--muted)]">
            <tr>
              <th className="px-4 py-3 font-semibold">{rowLabel}</th>
              {card.columns.map((column) => (
                <th className="px-4 py-3 font-semibold" key={column}>
                  {formatReportLabel(column)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-[color:var(--line)] bg-white">
            {card.rows.map((row) => (
              <tr key={row.id}>
                <td className={row.bold ? "px-4 py-3 font-extrabold text-[color:var(--ink)]" : "px-4 py-3 font-semibold text-[color:var(--ink)]"}>
                  {row.label}
                </td>
                {row.values.map((value, index) => (
                  <td className="px-4 py-3 text-[color:var(--ink)]" key={`${row.id}:${card.columns[index]}`}>
                    {formatMinorCurrency(value, "EUR", locale)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
