import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PriorAnalysisEvaluation, RecentEvaluation } from '../../../types/analysis';
import { PriorAnalysisEvaluationCard } from '../PriorAnalysisEvaluationCard';

const evaluation: PriorAnalysisEvaluation = {
  scope: 'stock',
  reportId: 41,
  reportDate: '2026-11-24',
  evaluatedAt: '2026-11-29T10:00:00',
  score: 72,
  level: 'medium',
  basis: 'full',
  direction: {
    expected: 'up',
    hit: true,
    detail: [{ name: '贵州茅台', expected: 'up', changePct: 2.4, hit: true }],
  },
  price: {
    idealBuy: 12.3,
    idealBuyHit: true,
    takeProfit: 15,
    takeProfitHit: false,
    stopLoss: 11.5,
    stopLossBreached: false,
  },
  target: { expectedPct: 21.95, actualPct: 8.13, progress: 0.37 },
  window: { start: '2026-11-25', end: '2026-11-28', tradeDays: 4 },
  penalties: ['未达目标价'],
};

const recentEvaluations: RecentEvaluation[] = [
  { reportId: 41, reportDate: '2026-11-24', score: 72, directionHit: true },
  { reportId: 40, reportDate: '2026-11-21', score: 48, directionHit: false },
  { reportId: 39, reportDate: '2026-11-20', score: 66, directionHit: true },
];

describe('PriorAnalysisEvaluationCard', () => {
  it('renders score, direction, price, target and penalties', () => {
    render(<PriorAnalysisEvaluationCard evaluation={evaluation} recentEvaluations={recentEvaluations} language="zh" />);

    expect(screen.getByTestId('prior-analysis-evaluation-card')).toBeInTheDocument();
    expect(screen.getAllByText('72').length).toBeGreaterThan(0);
    expect(screen.getByText('中')).toBeInTheDocument();
    expect(screen.getByText('价位达成')).toBeInTheDocument();
    expect(screen.getByText('37%')).toBeInTheDocument();
    expect(screen.getByText(/4 个交易日/)).toBeInTheDocument();
    expect(screen.getByText(/未达目标价/)).toBeInTheDocument();
    expect(screen.getByText('2/3 · 67%')).toBeInTheDocument();
  });

  it('renders empty state when no evaluation is available', () => {
    render(<PriorAnalysisEvaluationCard evaluation={null} language="zh" />);

    expect(screen.getByTestId('prior-evaluation-empty')).toBeInTheDocument();
    expect(screen.getByText('暂无可评估数据')).toBeInTheDocument();
  });

  it('marks direction-only basis and renders english copy', () => {
    render(
      <PriorAnalysisEvaluationCard
        evaluation={{ ...evaluation, basis: 'direction_only', price: {}, target: {} }}
        language="en"
      />,
    );

    expect(screen.getByText('Previous Analysis Review')).toBeInTheDocument();
    expect(screen.getByText('Direction-only basis')).toBeInTheDocument();
  });
});
