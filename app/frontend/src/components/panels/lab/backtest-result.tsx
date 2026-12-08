import { useAuthenticatedImage } from '@/hooks/use-authenticated-image';
// Phase 6G: verdict badge + IS/OOS metrics + 3 chart imgs + collapsible trade log.

import { backtestService } from '@/services/backtest-service';
import type { BacktestResponse } from '@/types/backtest';
import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { TradeLogTable } from './trade-log-table';

interface Props {
  backtestId: number;
}

const VERDICT_COLORS: Record<string, string> = {
  positive_edge: 'bg-green-100 text-green-900 border-green-300',
  weak: 'bg-yellow-100 text-yellow-900 border-yellow-300',
  underperform_bench: 'bg-orange-100 text-orange-900 border-orange-300',
  overfit: 'bg-red-100 text-red-900 border-red-300',
  reject: 'bg-red-100 text-red-900 border-red-400',
  insufficient: 'bg-gray-100 text-gray-700 border-gray-300',
};

export function BacktestResult({ backtestId }: Props) {
  const [bt, setBt] = useState<BacktestResponse | null>(null);
  const { t } = useTranslation();

  const reload = useCallback(() => {
    backtestService
      .get(backtestId)
      .then(setBt)
      .catch((e: Error) => toast.error(e.message));
  }, [backtestId]);

  useEffect(() => {
    reload();
  }, [reload]);

  if (!bt) return <div className="p-3 text-xs text-muted-foreground">{t('common.loading')}</div>;

  const verdictColor = VERDICT_COLORS[bt.verdict_label] || 'bg-muted';

  return (
    <div className="border-t p-3 space-y-3">
      {bt.confirmed_revision_id != null && <p className="text-xs">
        {t('draft.revision', {id: bt.confirmed_revision_id, version: bt.confirmed_version})}
        {' · '}{t(bt.source_scan_result_id == null ? 'draft.reportSource' : 'draft.source', {report: bt.source_report_id, signal: bt.source_scan_result_id})}
      </p>}
      <div className={`border rounded p-2 text-sm ${verdictColor}`}>
        <div className="font-bold uppercase">{t('lab.backtest.verdict', { label: bt.verdict_label })}</div>
        <div className="text-xs mt-1">{bt.verdict_text}</div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="border rounded overflow-hidden">
          <AuthenticatedImage
            src={backtestService.chartUrl(bt.id, 'equity_curve')}
            alt="Equity curve"
            className="w-full"
          />
        </div>
        <div className="space-y-1 text-xs">
          <table className="w-full">
            <thead>
              <tr className="text-muted-foreground">
                <td></td>
                <td className="text-right">IS</td>
                <td className="text-right">OOS</td>
                <td className="text-right">{t('lab.spec.benchmark')}</td>
              </tr>
            </thead>
            <tbody>
              <MetricRow
                label={t('lab.backtest.cagr')}
                is={bt.is_cagr}
                oos={bt.oos_cagr}
                bench={bt.benchmark_cagr}
                pct
              />
              <MetricRow label={t('lab.backtest.sharpe')} is={bt.is_sharpe} oos={bt.oos_sharpe} />
              <MetricRow label={t('lab.backtest.sortino')} is={bt.is_sortino} oos={bt.oos_sortino} />
              <MetricRow
                label={t('lab.backtest.maxDd')}
                is={bt.is_max_drawdown}
                oos={bt.oos_max_drawdown}
                pct
              />
              <MetricRow
                label={t('lab.backtest.winRate')}
                is={bt.is_win_rate}
                oos={bt.oos_win_rate}
                pct
              />
              <MetricRow
                label={t('lab.backtest.profitFactor')}
                is={bt.is_profit_factor}
                oos={bt.oos_profit_factor}
              />
              <MetricRow label={t('lab.backtest.trades')} is={bt.is_n_trades} oos={bt.oos_n_trades} />
            </tbody>
          </table>
          {bt.degradation_ratio != null && (
            <div className="text-xs text-muted-foreground">
              {t('lab.backtest.degradation', { value: bt.degradation_ratio.toFixed(2) })}
            </div>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div className="border rounded overflow-hidden">
          <AuthenticatedImage
            src={backtestService.chartUrl(bt.id, 'drawdown')}
            alt="Drawdown"
            className="w-full"
          />
        </div>
        <div className="border rounded overflow-hidden">
          <AuthenticatedImage
            src={backtestService.chartUrl(bt.id, 'monthly_heatmap')}
            alt="Monthly heatmap"
            className="w-full"
          />
        </div>
      </div>

      <TradeLogTable trades={(bt.trades_json as any[]) ?? []} />
    </div>
  );
}

interface MetricRowProps {
  label: string;
  is: number | null;
  oos: number | null;
  bench?: number | null;
  pct?: boolean;
}

function MetricRow({ label, is, oos, bench, pct }: MetricRowProps) {
  const fmt = (v: number | null | undefined) => {
    if (v == null) return '-';
    return pct ? `${(v * 100).toFixed(1)}%` : v.toFixed(2);
  };
  return (
    <tr>
      <td className="text-muted-foreground">{label}</td>
      <td className="text-right font-mono">{fmt(is)}</td>
      <td className="text-right font-mono">{fmt(oos)}</td>
      {bench !== undefined && <td className="text-right font-mono">{fmt(bench)}</td>}
    </tr>
  );
}

function AuthenticatedImage({ src, alt, className }: { src: string; alt: string; className?: string }) {
  const { url, error } = useAuthenticatedImage(src);
  const { t } = useTranslation();
  return error ? <p role="alert" className="p-3 text-sm text-red-600">{t('backtest.chartError')}</p>
    : url ? <img src={url} alt={alt} className={className} /> : <p className="p-3 text-xs">{t('common.loading')}</p>;
}
