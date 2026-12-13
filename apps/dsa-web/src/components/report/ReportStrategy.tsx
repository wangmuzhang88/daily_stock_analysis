import React, { useRef, useState } from 'react';
import type { ReportLanguage, ReportStrategy as ReportStrategyType } from '../../types/analysis';
import { Card } from '../common';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { DashboardPanelHeader } from '../dashboard';
import { alertsApi } from '../../api/alerts';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportStrategyProps {
  strategy?: ReportStrategyType;
  stockCode?: string;
  stockName?: string;
  language?: ReportLanguage;
}

interface StrategyItemProps {
  label: string;
  value?: string;
  tone: string;
}

interface LevelRule {
  key: 'idealBuy' | 'secondaryBuy' | 'stopLoss' | 'takeProfit';
  tone: string;
  direction: 'above' | 'below';
}

const LEVEL_RULES: LevelRule[] = [
  { key: 'idealBuy', tone: '--home-strategy-buy', direction: 'below' },
  { key: 'secondaryBuy', tone: '--home-strategy-secondary', direction: 'below' },
  { key: 'stopLoss', tone: '--home-strategy-stop', direction: 'below' },
  { key: 'takeProfit', tone: '--home-strategy-take', direction: 'above' },
];

const StrategyItem: React.FC<StrategyItemProps> = ({
  label,
  value,
  tone,
}) => (
  <div className="home-subpanel home-strategy-card p-3" style={{ ['--home-strategy-tone' as string]: `var(${tone})` }}>
    <div className="flex flex-col">
      <span className="home-strategy-label mb-0.5 text-xs">{label}</span>
      <span className="home-strategy-value text-lg font-bold font-mono" style={!value ? { color: 'var(--text-muted-text)' } : undefined}>
        {value || '—'}
      </span>
    </div>
    <div
      className="absolute bottom-0 left-0 right-0 h-0.5"
      style={{ background: `linear-gradient(90deg, transparent, var(${tone}), transparent)` }}
    />
  </div>
);

function parseLevelPrice(raw?: string): number | null {
  if (!raw) return null;
  // 报告里的点位常带条件描述（如「量比>1.3」「约0.75%」），先剔除这些非价格数字
  const cleaned = raw
    .replace(/量比[^\d]{0,4}\d+(?:\.\d+)?/g, ' ')
    .replace(/[><≥≤]\s*\d+(?:\.\d+)?/g, ' ')
    .replace(/约?\s*\d+(?:\.\d+)?%/g, ' ')
    .replace(/,/g, '');
  const match = cleaned.match(/\d+(?:\.\d+)?/);
  if (!match) return null;
  const value = Number(match[0]);
  return Number.isFinite(value) && value > 0 ? value : null;
}

/**
 * 策略点位区组件 - 终端风格
 */
export const ReportStrategy: React.FC<ReportStrategyProps> = ({
  strategy,
  stockCode,
  stockName,
  language = 'zh',
}) => {
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const inFlightRef = useRef(false);

  if (!strategy) {
    return null;
  }

  const reportLanguage = normalizeReportLanguage(language);
  const text = getReportText(reportLanguage);

  const strategyItems = [
    {
      label: text.idealBuy,
      value: strategy.idealBuy,
      tone: '--home-strategy-buy',
    },
    {
      label: text.secondaryBuy,
      value: strategy.secondaryBuy,
      tone: '--home-strategy-secondary',
    },
    {
      label: text.stopLoss,
      value: strategy.stopLoss,
      tone: '--home-strategy-stop',
    },
    {
      label: text.takeProfit,
      value: strategy.takeProfit,
      tone: '--home-strategy-take',
    },
  ];

  const candidates = LEVEL_RULES.flatMap((rule) => {
    const price = parseLevelPrice(strategy[rule.key]);
    if (price === null) {
      return [];
    }
    return [{ ...rule, price, label: text[rule.key] }];
  });

  const canCreateAlerts = Boolean(stockCode) && candidates.length > 0;
  const confirmMessage = `${text.addToAlertsMessage}\n${candidates
    .map((candidate) => `${candidate.label} ${candidate.price}（${candidate.direction === 'below' ? text.triggerBelow : text.triggerAbove}）`)
    .join('；')}`;

  const handleCreateAlerts = async () => {
    if (!stockCode || candidates.length === 0 || inFlightRef.current) {
      return;
    }
    inFlightRef.current = true;
    setSubmitting(true);
    try {
      const existing = await alertsApi.listRules({
        targetScope: 'single_symbol',
        target: stockCode,
        alertType: 'price_cross',
        pageSize: 100,
      });
      const existingKeys = new Set(
        (existing.items ?? []).map(
          (item) => `${item.parameters?.direction}:${Number(item.parameters?.price)}`,
        ),
      );

      let created = 0;
      let skipped = 0;
      let failed = 0;
      for (const candidate of candidates) {
        const signature = `${candidate.direction}:${candidate.price}`;
        if (existingKeys.has(signature)) {
          skipped += 1;
          continue;
        }
        try {
          await alertsApi.createRule({
            name: `${stockName || stockCode} ${candidate.label} ${candidate.price}`,
            targetScope: 'single_symbol',
            target: stockCode,
            alertType: 'price_cross',
            severity: candidate.key === 'stopLoss' ? 'warning' : 'info',
            enabled: true,
            parameters: { direction: candidate.direction, price: candidate.price },
          });
          created += 1;
        } catch {
          failed += 1;
        }
      }
      setFeedback(
        `${text.addToAlertsCreated} ${created} · ${text.addToAlertsSkipped} ${skipped} · ${text.addToAlertsFailed} ${failed}`,
      );
    } catch {
      setFeedback(text.addToAlertsError);
    } finally {
      inFlightRef.current = false;
      setSubmitting(false);
      setConfirmOpen(false);
    }
  };

  return (
    <Card variant="bordered" padding="md" className="home-panel-card">
      <DashboardPanelHeader
        eyebrow={text.strategyPoints}
        title={text.sniperLevels}
        className="mb-3"
        actions={(
          <button
            type="button"
            onClick={() => setConfirmOpen(true)}
            disabled={!canCreateAlerts || submitting}
            className="home-accent-link text-xs disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {text.addToAlerts}
          </button>
        )}
      />
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {strategyItems.map((item) => (
          <StrategyItem key={item.label} {...item} />
        ))}
      </div>
      {feedback && (
        <p role="status" className="mt-3 text-xs text-muted-text">
          {feedback}
        </p>
      )}
      <ConfirmDialog
        isOpen={confirmOpen}
        title={text.addToAlertsTitle}
        message={confirmMessage}
        confirmText={text.addToAlertsConfirm}
        cancelText={text.addToAlertsCancel}
        confirmDisabled={submitting}
        cancelDisabled={submitting}
        onConfirm={() => void handleCreateAlerts()}
        onCancel={() => setConfirmOpen(false)}
      />
    </Card>
  );
};
