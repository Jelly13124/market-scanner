import { Button } from '@/components/ui/button';
import { useTabsContext } from '@/contexts/tabs-context';
import { strategyService } from '@/services/strategy-service';
import { TabService } from '@/services/tab-service';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import type { ReportDraftScope } from '@/types/strategy';

export function CreateStrategyDraft({reportId, onOpen, canDraft, canAIDraft, canUseScanner}: {
  reportId: number; onOpen?: () => void; canDraft?: boolean; canAIDraft?: boolean; canUseScanner?: boolean;
}) {
  const { t } = useTranslation();
  const { openTab } = useTabsContext();
  const [busy, setBusy] = useState(false);
  const [scope, setScope] = useState<ReportDraftScope>('ticker');

  async function openDraft(ai: boolean) {
    setBusy(true);
    try {
      const strategy = ai
        ? await strategyService.fromAIReport(reportId, canUseScanner ? scope : 'ticker')
        : await strategyService.fromReport(reportId);
      onOpen?.();
      openTab({id: 'backtest', ...TabService.createBacktestTab(strategy.id)});
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <div className="flex flex-wrap items-center gap-2">
    {canDraft && <Button size="sm" variant="outline" disabled={busy} onClick={() => openDraft(false)}>{t('draft.create')}</Button>}
    {canAIDraft && <>
      {canUseScanner && <select className="rounded border bg-background p-1 text-sm" aria-label={t('draft.aiScope')}
        value={scope} disabled={busy} onChange={event => setScope(event.target.value as ReportDraftScope)}>
        <option value="ticker">{t('draft.aiTicker')}</option>
        <option value="scanner">{t('draft.aiScanner')}</option>
      </select>}
      <Button size="sm" variant="outline" disabled={busy} onClick={() => openDraft(true)}>
        {t(busy ? 'draft.generating' : 'draft.createAI')}
      </Button>
    </>}
  </div>;
}
