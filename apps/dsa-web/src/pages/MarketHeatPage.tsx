import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity } from 'lucide-react';
import { marketHeatApi } from '../api/marketHeat';
import {
  AppPage,
  Badge,
  Button,
  Card,
  EmptyState,
  InlineAlert,
  Loading,
  PageHeader,
} from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { MarketHeatItem, MarketHeatSnapshot } from '../types/marketHeat';
import { getDecisionActionTone } from '../utils/decisionAction';
import { formatDateTime } from '../utils/format';
import { formatSignedPct } from '../utils/portfolioFormat';

const getPriceChangeStyle = (changePct?: number | null): React.CSSProperties | undefined => {
  if (changePct == null) return undefined;
  if (changePct > 0) return { color: 'var(--home-price-up)' };
  if (changePct < 0) return { color: 'var(--home-price-down)' };
  return undefined;
};

const formatQuantity = (value: number): string =>
  value.toLocaleString('zh-CN', { maximumFractionDigits: 2 });

const MarketHeatPage: React.FC = () => {
  const { t } = useUiLanguage();
  const [snapshot, setSnapshot] = useState<MarketHeatSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const requestGeneration = useRef(0);

  useEffect(() => {
    document.title = `${t('marketHeat.title')} - DSA`;
  }, [t]);

  const load = useCallback(async () => {
    const generation = ++requestGeneration.current;
    setLoading(true);
    setError('');
    try {
      const nextSnapshot = await marketHeatApi.getSnapshot();
      if (generation !== requestGeneration.current) return;
      setSnapshot(nextSnapshot);
    } catch {
      if (generation !== requestGeneration.current) return;
      setSnapshot(null);
      setError(t('marketHeat.loadError'));
    } finally {
      if (generation === requestGeneration.current) setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
    return () => {
      requestGeneration.current += 1;
    };
  }, [load]);

  const renderHolding = (item: MarketHeatItem) => {
    if (!item.held) {
      return <span className="text-secondary-text">{t('marketHeat.notHeld')}</span>;
    }
    if (item.heldQuantity == null) {
      return <Badge variant="success">{t('marketHeat.held')}</Badge>;
    }
    return (
      <Badge variant="success">
        {t('marketHeat.heldQuantity', { quantity: formatQuantity(item.heldQuantity) })}
      </Badge>
    );
  };

  const renderAdvice = (item: MarketHeatItem) => {
    const advice = item.latestAdvice;
    if (!advice || (!advice.operationAdvice && !advice.date)) {
      return <span className="text-secondary-text">{t('marketHeat.noAdvice')}</span>;
    }
    return (
      <div className="flex flex-col items-start gap-1" title={advice.summary ?? undefined}>
        <Badge variant={getDecisionActionTone(null, null, advice.operationAdvice)}>
          {advice.operationAdvice ?? t('marketHeat.noAdvice')}
        </Badge>
        <span className="font-mono text-xs text-muted-text">{advice.date ?? '--'}</span>
      </div>
    );
  };

  const unavailable = !snapshot || snapshot.status !== 'ok' || snapshot.items.length === 0;

  return (
    <AppPage className="space-y-5">
      <PageHeader eyebrow="Market heat" title={t('marketHeat.title')} description={t('marketHeat.description')} />

      {error ? (
        <InlineAlert
          variant="danger"
          title={t('marketHeat.loadErrorTitle')}
          message={error}
          action={<Button size="sm" variant="secondary" onClick={() => void load()}>{t('common.retry')}</Button>}
        />
      ) : null}

      {loading && !snapshot ? <Loading label={t('marketHeat.loading')} /> : null}

      {snapshot ? (
        <>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-1 text-sm text-secondary-text">
            <span>
              {t('marketHeat.asOf')}: <strong className="font-medium text-foreground">{formatDateTime(snapshot.asOf)}</strong>
            </span>
            <span>
              {t('marketHeat.source')}: <strong className="font-medium text-foreground">{snapshot.source ?? t('marketHeat.sourceUnknown')}</strong>
            </span>
          </div>

          {snapshot.warnings.length > 0 ? (
            <InlineAlert
              variant="warning"
              title={t('marketHeat.degradedTitle')}
              message={snapshot.warnings.join(' · ')}
            />
          ) : null}

          {unavailable ? (
            <EmptyState
              icon={<Activity className="h-6 w-6" />}
              title={t('marketHeat.emptyTitle')}
              description={t('marketHeat.emptyDescription')}
            />
          ) : (
            <Card title={t('marketHeat.ranking')} variant="bordered" padding="md">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[720px] text-left text-sm">
                  <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
                    <tr>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.rank')}</th>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.code')}</th>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.name')}</th>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.changePct')}</th>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.holding')}</th>
                      <th className="px-3 py-2 font-medium">{t('marketHeat.latestAdvice')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/40">
                    {snapshot.items.map((item, index) => (
                      <tr key={`${item.code}-${index}`}>
                        <td className="px-3 py-3 font-mono text-secondary-text">{item.rank ?? index + 1}</td>
                        <td className="px-3 py-3 font-mono text-foreground">{item.code}</td>
                        <td className="px-3 py-3 text-foreground">{item.name || '--'}</td>
                        <td className="px-3 py-3 font-mono font-semibold" style={getPriceChangeStyle(item.changePct)}>
                          {formatSignedPct(item.changePct)}
                        </td>
                        <td className="px-3 py-3">{renderHolding(item)}</td>
                        <td className="px-3 py-3">{renderAdvice(item)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          )}
        </>
      ) : null}
    </AppPage>
  );
};

export default MarketHeatPage;
