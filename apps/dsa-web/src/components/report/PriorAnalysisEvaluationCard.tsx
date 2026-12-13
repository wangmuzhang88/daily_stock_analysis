import { useMemo } from 'react';
import { Gauge, History, Target, TrendingUp } from 'lucide-react';
import type {
  PriorAnalysisEvaluation,
  PriorEvaluationLevel,
  RecentEvaluation,
  ReportLanguage,
} from '../../types/analysis';
import { normalizeReportLanguage } from '../../utils/reportLanguage';
import { Card } from '../common';

const PRIOR_EVALUATION_TEXT: Record<ReportLanguage, {
  title: string;
  subtitle: string;
  empty: string;
  emptyHint: string;
  credibility: string;
  direction: string;
  price: string;
  target: string;
  window: string;
  expected: string;
  actual: string;
  progress: string;
  idealBuy: string;
  takeProfit: string;
  stopLoss: string;
  reached: string;
  notReached: string;
  breached: string;
  notBreached: string;
  tradeDays: string;
  penalties: string;
  recent: string;
  recentEmpty: string;
  directionOnly: string;
  hit: string;
  miss: string;
  expectedLabels: Record<string, string>;
  levelLabels: Record<PriorEvaluationLevel, string>;
  na: string;
}> = {
  zh: {
    title: '前次分析复盘',
    subtitle: '基于上一份报告与报告日后最多 5 个交易日',
    empty: '暂无可评估数据',
    emptyHint: '生成同一标的的下一份报告后，会自动评估上一份。',
    credibility: '可信度',
    direction: '方向命中',
    price: '价位达成',
    target: '目标达成率',
    window: '评估窗口',
    expected: '预期',
    actual: '实际',
    progress: '兑现',
    idealBuy: '理想买点',
    takeProfit: '目标价',
    stopLoss: '止损位',
    reached: '已触及',
    notReached: '未触及',
    breached: '已击穿',
    notBreached: '未击穿',
    tradeDays: '个交易日',
    penalties: '扣分原因',
    recent: '最近方向命中',
    recentEmpty: '暂无历史评估',
    directionOnly: '仅方向口径',
    hit: '命中',
    miss: '未命中',
    expectedLabels: {
      up: '看涨',
      down: '看跌',
      not_down: '不跌破',
      not_up: '不涨破',
      neutral: '震荡',
    },
    levelLabels: { high: '高', medium: '中', low: '低' },
    na: '-',
  },
  en: {
    title: 'Previous Analysis Review',
    subtitle: 'Compares the last report with up to 5 trading days after it',
    empty: 'No evaluable data yet',
    emptyHint: 'The previous report is evaluated automatically after the next report for the same target.',
    credibility: 'Credibility',
    direction: 'Direction',
    price: 'Price levels',
    target: 'Target progress',
    window: 'Window',
    expected: 'Expected',
    actual: 'Actual',
    progress: 'Progress',
    idealBuy: 'Ideal buy',
    takeProfit: 'Take profit',
    stopLoss: 'Stop loss',
    reached: 'Reached',
    notReached: 'Not reached',
    breached: 'Breached',
    notBreached: 'Not breached',
    tradeDays: 'trading days',
    penalties: 'Deductions',
    recent: 'Recent direction hits',
    recentEmpty: 'No past evaluations',
    directionOnly: 'Direction-only basis',
    hit: 'Hit',
    miss: 'Miss',
    expectedLabels: {
      up: 'Bullish',
      down: 'Bearish',
      not_down: 'Not below',
      not_up: 'Not above',
      neutral: 'Range-bound',
    },
    levelLabels: { high: 'High', medium: 'Medium', low: 'Low' },
    na: '-',
  },
  ko: {
    title: '이전 분석 리뷰',
    subtitle: '직전 보고서와 이후 최대 5거래일을 비교합니다',
    empty: '평가할 데이터가 없습니다',
    emptyHint: '같은 대상의 다음 보고서가 생성되면 직전 보고서를 자동으로 평가합니다.',
    credibility: '신뢰도',
    direction: '방향 적중',
    price: '가격대 달성',
    target: '목표 달성률',
    window: '평가 구간',
    expected: '예상',
    actual: '실제',
    progress: '진행',
    idealBuy: '이상 매수가',
    takeProfit: '목표가',
    stopLoss: '손절가',
    reached: '도달',
    notReached: '미도달',
    breached: '이탈',
    notBreached: '미이탈',
    tradeDays: '거래일',
    penalties: '감점 사유',
    recent: '최근 방향 적중',
    recentEmpty: '과거 평가 없음',
    directionOnly: '방향 기준만 적용',
    hit: '적중',
    miss: '미적중',
    expectedLabels: {
      up: '상승',
      down: '하락',
      not_down: '하락 방지',
      not_up: '상승 제한',
      neutral: '횡보',
    },
    levelLabels: { high: '높음', medium: '보통', low: '낮음' },
    na: '-',
  },
};

const LEVEL_CLASS: Record<PriorEvaluationLevel, string> = {
  high: 'bg-success/10 text-success',
  medium: 'bg-warning/10 text-warning',
  low: 'bg-danger/10 text-danger',
};

const SCORE_BAR_CLASS: Record<PriorEvaluationLevel, string> = {
  high: 'bg-success',
  medium: 'bg-warning',
  low: 'bg-danger',
};

const finiteNumber = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

const clampScore = (value: unknown): number => {
  const number = finiteNumber(value);
  if (number === null) return 0;
  return Math.max(0, Math.min(100, Math.round(number)));
};

const formatPct = (value: unknown, na: string): string => {
  const number = finiteNumber(value);
  if (number === null) return na;
  return `${number > 0 ? '+' : ''}${number.toFixed(2)}%`;
};

const formatLevel = (value: unknown, na: string): string => {
  const number = finiteNumber(value);
  return number === null ? na : number.toFixed(2);
};

const resolveLevel = (value: unknown): PriorEvaluationLevel => {
  if (value === 'high' || value === 'medium' || value === 'low') return value;
  return 'low';
};

export interface PriorAnalysisEvaluationCardProps {
  evaluation?: PriorAnalysisEvaluation | null;
  recentEvaluations?: RecentEvaluation[];
  language?: ReportLanguage | string | null;
  className?: string;
}

export const PriorAnalysisEvaluationCard = ({
  evaluation,
  recentEvaluations,
  language,
  className = '',
}: PriorAnalysisEvaluationCardProps) => {
  const reportLanguage = normalizeReportLanguage(language);
  const text = PRIOR_EVALUATION_TEXT[reportLanguage];
  const recent = useMemo(() => recentEvaluations ?? [], [recentEvaluations]);

  const score = clampScore(evaluation?.score);
  const level = resolveLevel(evaluation?.level);
  const direction = evaluation?.direction;
  const price = evaluation?.price;
  const target = evaluation?.target;
  const window = evaluation?.window;
  const details = direction?.detail ?? [];

  const recentStats = useMemo(() => {
    const valid = recent.filter((item) => typeof item.directionHit === 'boolean');
    const hits = valid.filter((item) => item.directionHit).length;
    return { total: valid.length, hits };
  }, [recent]);

  const hitLabel = (hit: unknown, yes: string, no: string): string => {
    if (typeof hit !== 'boolean') return text.na;
    return hit ? yes : no;
  };

  const expectedLabel = (value: unknown): string => {
    const key = typeof value === 'string' ? value : '';
    return text.expectedLabels[key] ?? (key || text.na);
  };

  return (
    <div data-testid="prior-analysis-evaluation-card" className={className}>
      <Card variant="bordered" padding="md" className="home-panel-card text-left">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Gauge className="h-4 w-4" aria-hidden="true" />
            </span>
            <h3 className="text-base font-semibold text-foreground">{text.title}</h3>
            {evaluation?.basis === 'direction_only' ? (
              <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs font-semibold text-primary">
                {text.directionOnly}
              </span>
            ) : null}
            {evaluation ? (
              <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${LEVEL_CLASS[level]}`}>
                {text.levelLabels[level]}
              </span>
            ) : null}
          </div>
          <span className="text-xs text-muted-text">{text.subtitle}</span>
        </div>

        {!evaluation ? (
          <div data-testid="prior-evaluation-empty" className="rounded-lg border border-subtle p-4 text-center">
            <p className="text-sm font-medium text-foreground">{text.empty}</p>
            <p className="mt-1 text-xs text-secondary-text">{text.emptyHint}</p>
          </div>
        ) : (
          <>
            <div className="flex flex-col gap-3 md:flex-row md:items-end">
              <div className="md:w-44">
                <p className="label-uppercase">{text.credibility}</p>
                <p className="mt-1 flex items-end gap-1">
                  <span className="text-4xl font-bold leading-none text-foreground">{score}</span>
                  <span className="pb-1 text-xs text-secondary-text">/100</span>
                </p>
              </div>
              <div className="flex-1">
                <div className="h-2 w-full overflow-hidden rounded-full bg-subtle/50">
                  <div
                    className={`h-full rounded-full ${SCORE_BAR_CLASS[level]}`}
                    style={{ width: `${score}%` }}
                  />
                </div>
                {evaluation.reportDate ? (
                  <p className="mt-2 text-xs text-muted-text">
                    {text.window}: {window?.start ?? text.na} ~ {window?.end ?? text.na}
                    {' · '}
                    {typeof window?.tradeDays === 'number' ? `${window.tradeDays} ${text.tradeDays}` : text.na}
                  </p>
                ) : null}
              </div>
            </div>

            <div className="mt-4 grid grid-cols-1 gap-2 text-sm md:grid-cols-3">
              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase flex items-center gap-1">
                  <TrendingUp className="h-3.5 w-3.5" aria-hidden="true" />
                  {text.direction}
                </p>
                <p className="mt-1 font-semibold text-foreground">
                  {hitLabel(direction?.hit, text.hit, text.miss)}
                </p>
                <p className="mt-1 text-xs text-secondary-text">
                  {text.expected} {expectedLabel(direction?.expected)}
                  {' · '}
                  {text.actual} {formatPct(details[0]?.changePct, text.na)}
                </p>
              </div>

              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase">{text.price}</p>
                <ul className="mt-1 space-y-1 text-xs text-secondary-text">
                  <li className="flex items-center justify-between gap-2">
                    <span>{text.idealBuy} {formatLevel(price?.idealBuy, text.na)}</span>
                    <span>{hitLabel(price?.idealBuyHit, text.reached, text.notReached)}</span>
                  </li>
                  <li className="flex items-center justify-between gap-2">
                    <span>{text.takeProfit} {formatLevel(price?.takeProfit, text.na)}</span>
                    <span>{hitLabel(price?.takeProfitHit, text.reached, text.notReached)}</span>
                  </li>
                  <li className="flex items-center justify-between gap-2">
                    <span>{text.stopLoss} {formatLevel(price?.stopLoss, text.na)}</span>
                    <span>
                      {typeof price?.stopLossBreached === 'boolean'
                        ? price.stopLossBreached
                          ? text.breached
                          : text.notBreached
                        : text.na}
                    </span>
                  </li>
                </ul>
              </div>

              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase flex items-center gap-1">
                  <Target className="h-3.5 w-3.5" aria-hidden="true" />
                  {text.target}
                </p>
                <p className="mt-1 font-semibold text-foreground">
                  {typeof target?.progress === 'number'
                    ? `${Math.round(target.progress * 100)}%`
                    : text.na}
                </p>
                <p className="mt-1 text-xs text-secondary-text">
                  {text.expected} {formatPct(target?.expectedPct, text.na)}
                  {' · '}
                  {text.actual} {formatPct(target?.actualPct, text.na)}
                </p>
              </div>
            </div>

            {details.length > 1 ? (
              <ul className="mt-3 divide-y divide-subtle/50">
                {details.map((item, index) => (
                  <li
                    key={`${item.name ?? 'index'}-${index}`}
                    className="flex items-center justify-between gap-3 py-1.5 text-xs"
                  >
                    <span className="min-w-0 truncate text-secondary-text">{item.name}</span>
                    <span className="flex shrink-0 items-center gap-3">
                      <span className="text-muted-text">{expectedLabel(item.expected)}</span>
                      <span
                        className={`w-16 text-right font-mono ${
                          (finiteNumber(item.changePct) ?? 0) >= 0 ? 'text-success' : 'text-danger'
                        }`}
                      >
                        {formatPct(item.changePct, text.na)}
                      </span>
                      <span className={item.hit ? 'text-success' : 'text-danger'}>
                        {hitLabel(item.hit, text.hit, text.miss)}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}

            {evaluation.penalties && evaluation.penalties.length > 0 ? (
              <p className="mt-3 text-xs text-warning">
                {text.penalties}: {evaluation.penalties.join(' · ')}
              </p>
            ) : null}
          </>
        )}

        <div className="mt-4 border-t border-subtle/60 pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="label-uppercase flex items-center gap-1">
              <History className="h-3.5 w-3.5" aria-hidden="true" />
              {text.recent}
            </p>
            {recentStats.total > 0 ? (
              <span className="text-xs text-secondary-text">
                {recentStats.hits}/{recentStats.total} ·{' '}
                {Math.round((recentStats.hits / recentStats.total) * 100)}%
              </span>
            ) : null}
          </div>
          {recent.length === 0 ? (
            <p className="mt-1.5 text-xs text-muted-text">{text.recentEmpty}</p>
          ) : (
            <ul className="mt-1.5 grid grid-cols-1 gap-1 sm:grid-cols-2">
              {recent.slice(0, 10).map((item, index) => {
                const itemScore = clampScore(item.score);
                return (
                  <li
                    key={`${item.reportId ?? 'recent'}-${index}`}
                    className="flex items-center justify-between gap-2 text-xs"
                  >
                    <span className="min-w-0 truncate text-secondary-text">
                      {item.reportDate ?? text.na}
                    </span>
                    <span className="flex shrink-0 items-center gap-2">
                      <span className={item.directionHit ? 'text-success' : 'text-danger'}>
                        {hitLabel(item.directionHit, text.hit, text.miss)}
                      </span>
                      <span className="w-14 text-right font-mono text-muted-text">{itemScore}</span>
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </Card>
    </div>
  );
};

export default PriorAnalysisEvaluationCard;
