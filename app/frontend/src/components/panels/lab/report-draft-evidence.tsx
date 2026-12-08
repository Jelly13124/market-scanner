import type { ReportDraftNotes } from '@/types/strategy';
import { useTranslation } from 'react-i18next';

export function ReportDraftEvidence({notes}: {notes: ReportDraftNotes}) {
  const { t } = useTranslation();
  return <section className="space-y-2 rounded border p-3 text-sm">
    <h4 className="font-medium">{t('draft.aiEvidence')}</h4>
    {notes.evidence.map(({rule, quote}, index) =>
      <div key={index}>
        <span className="font-medium">{t(rule === 'stop_loss' ? 'backtest.stop' : `dailyRules.${rule}`)}</span>
        <blockquote className="border-l pl-2">{quote}</blockquote>
      </div>)}
    {notes.default_stop_loss && <p>{t('draft.defaultStop')}</p>}
    {notes.unresolved.length > 0 && <>
      <h4>{t('draft.unresolved')}</h4>
      <ul className="list-disc pl-5">{notes.unresolved.map((item, index) => <li key={index}>{item}</li>)}</ul>
    </>}
  </section>;
}
