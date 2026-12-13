import { useMemo, useState } from 'react';
import { Layers } from 'lucide-react';
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip as ChartTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type {
  ReportLanguage,
  SectorFundFlowCumulative,
  SectorFundFlowDaily,
  SectorFundFlowDailySeries,
  SectorFundFlowPayload,
  SectorFundFlowRankItem,
  SectorFundFlowSeries,
  SectorFundFlowStock,
} from '../../types/analysis';
import { normalizeReportLanguage } from '../../utils/reportLanguage';
import { rollingSumValues } from '../../utils/sectorFundFlow';
import { Card } from '../common';

const SERIES_COLORS = [
  '#2563eb',
  '#f97316',
  '#10b981',
  '#a855f7',
  '#ef4444',
  '#14b8a6',
  '#eab308',
  '#ec4899',
  '#6366f1',
  '#84cc16',
];

const DEFAULT_VISIBLE_SERIES = 5;
const MAX_VISIBLE_SERIES = 10;

const SECTOR_FLOW_TEXT: Record<ReportLanguage, {
  title: string;
  subtitle: string;
  subtitleRanking: string;
  topInflow: string;
  bottomInflow: string;
  cumulative5: string;
  cumulative20: string;
  coverage: string;
  hint: string;
  unit: string;
  tabIntraday: string;
  tabDaily: string;
  dailySubtitle: string;
  dailySubtitle5: string;
  dailySubtitle20: string;
  window1: string;
  window5: string;
  window20: string;
  topStocks: string;
  noTopStocks: string;
  unavailableHint: string;
}> = {
  zh: {
    title: '板块资金动向',
    subtitle: '当日累计主力净流入',
    subtitleRanking: '板块资金排行（降级源，无分时曲线）',
    topInflow: '净流入居前',
    bottomInflow: '净流出居前',
    cumulative5: '5日累计净流入居前',
    cumulative20: '20日累计净流入居前',
    coverage: '覆盖板块',
    hint: '点击图例切换曲线',
    unit: '亿元',
    tabIntraday: '当日资金流',
    tabDaily: '日线净流入',
    dailySubtitle: '近 60 个交易日主力净流入',
    dailySubtitle5: '近 60 个交易日 5 日滚动累计主力净流入',
    dailySubtitle20: '近 60 个交易日 20 日滚动累计主力净流入',
    window1: '近1日',
    window5: '5日累计',
    window20: '20日累计',
    topStocks: '板块个股 Top10',
    noTopStocks: '暂无个股数据',
    unavailableHint: '板块资金数据暂不可用，数据源恢复后重新生成复盘即可恢复。',
  },
  en: {
    title: 'Sector Fund Flow',
    subtitle: 'Intraday cumulative net main inflow',
    subtitleRanking: 'Sector fund ranking (fallback source, no intraday curve)',
    topInflow: 'Largest inflows',
    bottomInflow: 'Largest outflows',
    cumulative5: 'Top 5-day cumulative inflows',
    cumulative20: 'Top 20-day cumulative inflows',
    coverage: 'Boards',
    hint: 'Click a legend item to toggle the line',
    unit: '100M CNY',
    tabIntraday: 'Intraday flow',
    tabDaily: 'Daily net inflow',
    dailySubtitle: 'Main net inflow over the last 60 trading days',
    dailySubtitle5: 'Rolling 5-day main net inflow over the last 60 trading days',
    dailySubtitle20: 'Rolling 20-day main net inflow over the last 60 trading days',
    window1: '1D',
    window5: '5D sum',
    window20: '20D sum',
    topStocks: 'Top 10 stocks by board',
    noTopStocks: 'No stock data',
    unavailableHint: 'Sector fund flow data is temporarily unavailable. Regenerate the review after the data source recovers.',
  },
  ko: {
    title: '섹터 자금 동향',
    subtitle: '당일 누적 주력 순유입',
    subtitleRanking: '섹터 자금 순위 (대체 소스, 분시 곡선 없음)',
    topInflow: '순유입 상위',
    bottomInflow: '순유출 상위',
    cumulative5: '5일 누적 순유입 상위',
    cumulative20: '20일 누적 순유입 상위',
    coverage: '대상 섹터',
    hint: '범례를 클릭해 곡선을 전환',
    unit: '억 위안',
    tabIntraday: '당일 자금 흐름',
    tabDaily: '일별 순유입',
    dailySubtitle: '최근 60거래일 주력 순유입',
    dailySubtitle5: '최근 60거래일 5일 누적 주력 순유입',
    dailySubtitle20: '최근 60거래일 20일 누적 주력 순유입',
    window1: '1일',
    window5: '5일 누적',
    window20: '20일 누적',
    topStocks: '섹터 상위 10 종목',
    noTopStocks: '종목 데이터 없음',
    unavailableHint: '섹터 자금 데이터를 일시적으로 사용할 수 없습니다. 데이터 소스 복구 후 리뷰를 다시 생성하면 표시됩니다.',
  },
};

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

const finiteNumber = (value: unknown): number | null => {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
};

const formatYi = (value: number | null): string => {
  if (value === null) return '-';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}`;
};

const formatPct = (value: number | null): string => {
  if (value === null) return '-';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;
};

const normalizeSeries = (value: unknown): SectorFundFlowSeries | null => {
  const record = asRecord(value);
  if (!record) return null;
  const rawValues = Array.isArray(record.values) ? record.values : [];
  const values = rawValues.map((item) => finiteNumber(item));
  if (values.length === 0) return null;
  return {
    code: typeof record.code === 'string' ? record.code : undefined,
    name: typeof record.name === 'string' ? record.name : undefined,
    netInflow: finiteNumber(record.netInflow ?? record.net_inflow),
    values,
  };
};

const normalizeRankItems = (value: unknown): Array<{ code: string; name: string; netInflow: number | null }> => {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => {
      const record = asRecord(item);
      if (!record) return null;
      const name = typeof record.name === 'string' ? record.name : '';
      if (!name) return null;
      return {
        code: typeof record.code === 'string' ? record.code : name,
        name,
        netInflow: finiteNumber(record.netInflow ?? record.net_inflow),
      };
    })
    .filter((item): item is { code: string; name: string; netInflow: number | null } => item !== null);
};

const normalizeStocks = (value: unknown): SectorFundFlowStock[] => {
  if (!Array.isArray(value)) return [];
  const stocks: SectorFundFlowStock[] = [];
  value.forEach((item) => {
    const record = asRecord(item);
    if (!record) return;
    const code = typeof record.code === 'string' ? record.code : '';
    const name = typeof record.name === 'string' ? record.name : '';
    if (!code && !name) return;
    stocks.push({
      code,
      name,
      price: finiteNumber(record.price),
      changePct: finiteNumber(record.changePct ?? record.change_pct),
      netInflow: finiteNumber(record.netInflow ?? record.net_inflow),
    });
  });
  return stocks;
};

const normalizeDailySeries = (value: unknown): SectorFundFlowDailySeries | null => {
  const record = asRecord(value);
  if (!record) return null;
  const rawValues = Array.isArray(record.values) ? record.values : [];
  const values = rawValues.map((item) => finiteNumber(item));
  if (values.length === 0) return null;
  return {
    code: typeof record.code === 'string' ? record.code : undefined,
    name: typeof record.name === 'string' ? record.name : undefined,
    values,
    topStocks: normalizeStocks(record.topStocks ?? record.top_stocks),
  };
};

const normalizeDaily = (value: unknown): SectorFundFlowDaily | null => {
  const record = asRecord(value);
  if (!record) return null;
  const dates = (Array.isArray(record.dates) ? record.dates : [])
    .map((item) => (typeof item === 'string' ? item : ''))
    .filter((item) => item !== '');
  if (dates.length === 0) return null;

  const series = (Array.isArray(record.series) ? record.series : [])
    .map((item) => normalizeDailySeries(item))
    .filter((item): item is SectorFundFlowDailySeries => item !== null)
    .map((item) => ({ ...item, values: (item.values ?? []).slice(0, dates.length) }))
    .filter((item) => (item.values ?? []).length === dates.length);
  if (series.length === 0) return null;

  return {
    unit: typeof record.unit === 'string' ? record.unit : undefined,
    dates,
    series,
  };
};

const normalizeCumulativeBlock = (
  value: unknown,
): { top: SectorFundFlowRankItem[]; bottom: SectorFundFlowRankItem[] } | null => {
  const record = asRecord(value);
  if (!record) return null;
  const top = normalizeRankItems(record.top);
  const bottom = normalizeRankItems(record.bottom);
  if (top.length === 0 && bottom.length === 0) return null;
  return { top, bottom };
};

const normalizeCumulative = (value: unknown): SectorFundFlowCumulative | null => {
  const record = asRecord(value);
  if (!record) return null;
  const d5 = normalizeCumulativeBlock(record.d5);
  const d20 = normalizeCumulativeBlock(record.d20);
  if (!d5 && !d20) return null;
  return {
    ...(d5 ? { d5 } : {}),
    ...(d20 ? { d20 } : {}),
  };
};

const resolveSectorFundFlow = (payload?: unknown): SectorFundFlowPayload | null => {
  const scoped = asRecord(payload);
  if (!scoped) return null;
  const raw = asRecord(scoped.sectorFundFlow) ?? asRecord(scoped.sector_fund_flow);
  if (!raw) return null;

  const rawTimes = Array.isArray(raw.times) ? raw.times : [];
  const times = rawTimes
    .map((item) => (typeof item === 'string' ? item : ''))
    .filter((item) => item !== '');

  const series = (Array.isArray(raw.series) ? raw.series : [])
    .map((item) => normalizeSeries(item))
    .filter((item): item is SectorFundFlowSeries => item !== null)
    .map((item) => ({
      ...item,
      values: (item.values ?? []).slice(0, times.length),
    }))
    .filter((item) => times.length > 0 && (item.values ?? []).length === times.length);

  const ranking = asRecord(raw.ranking);
  const topRanking = normalizeRankItems(ranking?.top);
  const bottomRanking = normalizeRankItems(ranking?.bottom);
  // 降级源只下发排行（无 times/series），此时也应渲染卡片
  if (
    times.length === 0
    && series.length === 0
    && topRanking.length === 0
    && bottomRanking.length === 0
  ) {
    return null;
  }

  return {
    status: typeof raw.status === 'string' ? raw.status : undefined,
    mode: typeof raw.mode === 'string' ? raw.mode : undefined,
    tradeDate: typeof raw.tradeDate === 'string' ? raw.tradeDate : typeof raw.trade_date === 'string' ? raw.trade_date : undefined,
    unit: typeof raw.unit === 'string' ? raw.unit : undefined,
    asOf: typeof raw.asOf === 'string' ? raw.asOf : typeof raw.as_of === 'string' ? raw.as_of : undefined,
    boardCount: finiteNumber(raw.boardCount ?? raw.board_count),
    times,
    series,
    ranking: {
      top: topRanking,
      bottom: bottomRanking,
    },
    cumulative: normalizeCumulative(raw.cumulative),
    daily: normalizeDaily(raw.daily),
    source: typeof raw.source === 'string' ? raw.source : undefined,
    warnings: Array.isArray(raw.warnings) ? raw.warnings.filter((item): item is string => typeof item === 'string') : [],
  };
};

const lastFiniteValue = (values: Array<number | null> | undefined): number | null => {
  if (!values || values.length === 0) return null;
  for (let index = values.length - 1; index >= 0; index -= 1) {
    const value = values[index];
    if (typeof value === 'number') return value;
  }
  return null;
};

export interface SectorFundFlowCardProps {
  /** 大盘复盘 payload（cn scope 或整个 payload），内部同时兼容 snake_case / camelCase */
  payload?: unknown;
  language?: ReportLanguage | string | null;
}

export const SectorFundFlowCard = ({ payload, language }: SectorFundFlowCardProps) => {
  const text = SECTOR_FLOW_TEXT[normalizeReportLanguage(language)];
  const resolved = useMemo(() => resolveSectorFundFlow(payload), [payload]);
  const unavailable = useMemo(() => {
    const scoped = asRecord(payload);
    if (!scoped) return false;
    return (scoped.sectorFundFlowStatus ?? scoped.sector_fund_flow_status) === 'unavailable';
  }, [payload]);
  const times = useMemo(() => resolved?.times ?? [], [resolved]);
  const series = useMemo(() => resolved?.series ?? [], [resolved]);
  const daily = resolved?.daily ?? null;

  const orderedSeries = useMemo(
    () => [...series].sort((a, b) => Math.abs(b.netInflow ?? 0) - Math.abs(a.netInflow ?? 0)),
    [series],
  );

  const initialSelection = useMemo(
    () => orderedSeries.slice(0, DEFAULT_VISIBLE_SERIES).map((item) => item.name ?? ''),
    [orderedSeries],
  );
  const [selected, setSelected] = useState<string[] | null>(null);
  const [activeTab, setActiveTab] = useState<'intraday' | 'daily'>('intraday');
  const [dailyWindow, setDailyWindow] = useState<1 | 5 | 20>(1);
  const [expandedBoards, setExpandedBoards] = useState<string[]>([]);
  const activeNames = selected ?? initialSelection;

  const chartData = useMemo(() => {
    return times.map((time, index) => {
      const datum: Record<string, string | number | null> = { time };
      orderedSeries.forEach((item) => {
        if (!item.name) return;
        const value = item.values?.[index];
        datum[item.name] = typeof value === 'number' ? value : null;
      });
      return datum;
    });
  }, [orderedSeries, times]);

  const dailyChartData = useMemo(() => {
    if (!daily?.dates?.length) return [];
    const rolledValues = new Map<string, Array<number | null>>();
    (daily.series ?? []).forEach((item) => {
      if (!item.name) return;
      rolledValues.set(
        item.name,
        dailyWindow === 1 ? (item.values ?? []) : rollingSumValues(item.values ?? [], dailyWindow),
      );
    });
    return daily.dates.map((date, index) => {
      const datum: Record<string, string | number | null> = { date };
      (daily.series ?? []).forEach((item) => {
        if (!item.name) return;
        const value = rolledValues.get(item.name)?.[index];
        datum[item.name] = typeof value === 'number' ? value : null;
      });
      return datum;
    });
  }, [daily, dailyWindow]);

  const toggleSeries = (name: string) => {
    setSelected((previous) => {
      const current = previous ?? initialSelection;
      if (current.includes(name)) {
        return current.filter((item) => item !== name);
      }
      if (current.length >= MAX_VISIBLE_SERIES) {
        return previous ?? initialSelection;
      }
      return [...current, name];
    });
  };

  const toggleBoard = (name: string) => {
    setExpandedBoards((previous) =>
      previous.includes(name) ? previous.filter((item) => item !== name) : [...previous, name],
    );
  };

  if (!resolved) {
    if (!unavailable) {
      return null;
    }
    return (
      <div data-testid="sector-fund-flow-card">
        <Card variant="bordered" padding="md" className="home-panel-card text-left">
          <div className="flex items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Layers className="h-4 w-4" aria-hidden="true" />
            </span>
            <h3 className="text-base font-semibold text-foreground">{text.title}</h3>
          </div>
          <p className="mt-2 text-xs text-muted-text">{text.unavailableHint}</p>
        </Card>
      </div>
    );
  }

  const visible = orderedSeries.filter((item) => item.name && activeNames.includes(item.name));
  const hasIntraday = times.length > 0 && orderedSeries.length > 0;
  const topRanking = resolved.ranking?.top ?? [];
  const bottomRanking = resolved.ranking?.bottom ?? [];
  const dailySeries = daily?.series ?? [];
  const hasDaily = Boolean(daily && daily.dates?.length && dailySeries.length > 0);
  const showDaily = hasDaily && activeTab === 'daily';
  const dailySubtitle = dailyWindow === 5
    ? text.dailySubtitle5
    : dailyWindow === 20
      ? text.dailySubtitle20
      : text.dailySubtitle;
  const subtitle = !hasIntraday ? text.subtitleRanking : showDaily ? dailySubtitle : text.subtitle;
  const legendNames = new Set(orderedSeries.map((item) => item.name).filter(Boolean) as string[]);
  const visibleDaily = showDaily
    ? dailySeries.filter((item) => !item.name || !legendNames.has(item.name) || activeNames.includes(item.name))
    : [];
  // 降级源（同花顺）只下发排行，没有分时曲线时按排行列表渲染
  const cumulative = resolved.cumulative ?? null;
  const rankOnlyGroups = hasIntraday
    ? []
    : [
      { key: 'd1-top', label: text.topInflow, items: topRanking },
      { key: 'd1-bottom', label: text.bottomInflow, items: bottomRanking },
      { key: 'd5-top', label: text.cumulative5, items: cumulative?.d5?.top ?? [] },
      { key: 'd20-top', label: text.cumulative20, items: cumulative?.d20?.top ?? [] },
    ].filter((group) => group.items.length > 0);

  const colorFor = (name?: string, fallbackIndex = 0) => {
    const index = orderedSeries.findIndex((candidate) => candidate.name === name);
    return SERIES_COLORS[(index >= 0 ? index : fallbackIndex) % SERIES_COLORS.length];
  };

  return (
    <div data-testid="sector-fund-flow-card">
      <Card variant="bordered" padding="md" className="home-panel-card text-left">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Layers className="h-4 w-4" aria-hidden="true" />
            </span>
            <h3 className="text-base font-semibold text-foreground">{text.title}</h3>
            {resolved.tradeDate ? (
              <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs font-semibold text-primary">
                {resolved.tradeDate}
              </span>
            ) : null}
          </div>
          <span className="text-xs text-muted-text">
            {[
              subtitle,
              resolved.boardCount ? `${text.coverage} ${resolved.boardCount}` : '',
              resolved.source ?? '',
            ].filter(Boolean).join(' · ')}
          </span>
        </div>

        {hasIntraday && hasDaily ? (
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <div className="inline-flex gap-0.5 rounded-lg bg-subtle/40 p-0.5 text-xs" role="tablist">
              {([
                { key: 'intraday' as const, label: text.tabIntraday },
                { key: 'daily' as const, label: text.tabDaily },
              ]).map((tab) => {
                const isActive = activeTab === tab.key;
                return (
                  <button
                    key={tab.key}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    onClick={() => setActiveTab(tab.key)}
                    className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                      isActive ? 'bg-base text-foreground shadow-sm' : 'text-muted-text hover:text-foreground'
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
            {showDaily ? (
              <div
                className="inline-flex gap-0.5 rounded-lg bg-subtle/40 p-0.5 text-xs"
                role="group"
                aria-label={text.dailySubtitle}
              >
                {([
                  { value: 1 as const, label: text.window1 },
                  { value: 5 as const, label: text.window5 },
                  { value: 20 as const, label: text.window20 },
                ]).map((option) => {
                  const isActive = dailyWindow === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => setDailyWindow(option.value)}
                      aria-pressed={isActive}
                      className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                        isActive ? 'bg-base text-foreground shadow-sm' : 'text-muted-text hover:text-foreground'
                      }`}
                    >
                      {option.label}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}

        {hasIntraday ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div className={showDaily ? 'lg:col-span-3' : 'lg:col-span-2'}>
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                {showDaily ? (
                  <LineChart data={dailyChartData} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="currentColor" className="text-subtle" opacity={0.3} />
                    <XAxis
                      dataKey="date"
                      tick={{ fontSize: 10 }}
                      tickLine={false}
                      axisLine={false}
                      minTickGap={40}
                      className="text-muted-text"
                      tickFormatter={(value: string) => (typeof value === 'string' ? value.slice(5) : value)}
                    />
                    <YAxis
                      tick={{ fontSize: 10 }}
                      tickLine={false}
                      axisLine={false}
                      width={48}
                      className="text-muted-text"
                      tickFormatter={(value: number) => `${value}`}
                    />
                    <ChartTooltip />
                    <ReferenceLine y={0} stroke="currentColor" className="text-subtle" strokeDasharray="4 4" />
                    {visibleDaily.map((item, index) => (
                      <Line
                        key={item.name ?? item.code ?? index}
                        type="monotone"
                        dataKey={item.name ?? item.code ?? ''}
                        name={item.name ?? item.code ?? ''}
                        unit={` ${daily?.unit ?? text.unit}`}
                        stroke={colorFor(item.name, index)}
                        strokeWidth={1.6}
                        dot={false}
                        isAnimationActive={false}
                      />
                    ))}
                  </LineChart>
                ) : (
                  <LineChart data={chartData} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="currentColor" className="text-subtle" opacity={0.3} />
                    <XAxis
                      dataKey="time"
                      tick={{ fontSize: 10 }}
                      tickLine={false}
                      axisLine={false}
                      minTickGap={40}
                      className="text-muted-text"
                    />
                    <YAxis
                      tick={{ fontSize: 10 }}
                      tickLine={false}
                      axisLine={false}
                      width={48}
                      className="text-muted-text"
                      tickFormatter={(value: number) => `${value}`}
                    />
                    <ChartTooltip />
                    <ReferenceLine y={0} stroke="currentColor" className="text-subtle" strokeDasharray="4 4" />
                    {visible.map((item) => (
                      <Line
                        key={item.name}
                        type="monotone"
                        dataKey={item.name}
                        name={item.name}
                        unit={` ${text.unit}`}
                        stroke={colorFor(item.name)}
                        strokeWidth={1.6}
                        dot={false}
                        isAnimationActive={false}
                        connectNulls
                      />
                    ))}
                  </LineChart>
                )}
              </ResponsiveContainer>
            </div>

            <div className="mt-2 flex flex-wrap gap-1.5">
              {orderedSeries.map((item) => {
                if (!item.name) return null;
                const isActive = activeNames.includes(item.name);
                return (
                  <button
                    key={item.name}
                    type="button"
                    onClick={() => toggleSeries(item.name as string)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 text-xs transition-colors ${
                      isActive
                        ? 'border-subtle bg-subtle/40 text-foreground'
                        : 'border-transparent bg-transparent text-muted-text hover:text-foreground'
                    }`}
                    aria-pressed={isActive}
                    title={text.hint}
                  >
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{
                        backgroundColor: colorFor(item.name),
                        opacity: isActive ? 1 : 0.35,
                      }}
                    />
                    <span className="font-medium">{item.name}</span>
                    <span className={`font-mono ${(item.netInflow ?? 0) >= 0 ? 'text-success' : 'text-danger'}`}>
                      {formatYi(item.netInflow ?? null)}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {showDaily ? null : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-1">
              {[
                { key: 'top', label: text.topInflow, items: topRanking },
                { key: 'bottom', label: text.bottomInflow, items: bottomRanking },
              ].map((group) => (
                <div key={group.key}>
                  <p className="label-uppercase">{group.label}</p>
                  <ul className="mt-1.5 space-y-1">
                    {group.items.map((item) => (
                      <li key={`${group.key}-${item.code}`} className="flex items-center justify-between gap-2 text-xs">
                        <span className="truncate text-secondary-text">{item.name}</span>
                        <span
                          className={`shrink-0 font-mono font-medium ${
                            (item.netInflow ?? 0) >= 0 ? 'text-success' : 'text-danger'
                          }`}
                        >
                          {formatYi(item.netInflow ?? null)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {rankOnlyGroups.map((group) => (
              <div key={group.key}>
                <p className="label-uppercase">{group.label}</p>
                <ul className="mt-1.5 space-y-1">
                  {group.items.map((item) => (
                    <li key={`${group.key}-${item.code}`} className="flex items-center justify-between gap-2 text-xs">
                      <span className="truncate text-secondary-text">{item.name}</span>
                      <span
                        className={`shrink-0 font-mono font-medium ${
                          (item.netInflow ?? 0) >= 0 ? 'text-success' : 'text-danger'
                        }`}
                      >
                        {formatYi(item.netInflow ?? null)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}

        {hasIntraday && showDaily ? (
          <div className="mt-4 border-t border-subtle/60 pt-3">
            <p className="label-uppercase">{text.topStocks}</p>
            <ul className="mt-1.5 divide-y divide-subtle/50">
              {dailySeries.map((item, index) => {
                const name = item.name ?? item.code ?? `#${index + 1}`;
                const isExpanded = expandedBoards.includes(name);
                const stocks = item.topStocks ?? [];
                const latest = lastFiniteValue(item.values);
                return (
                  <li key={`board-${item.code ?? name}`} className="py-1.5">
                    <button
                      type="button"
                      onClick={() => toggleBoard(name)}
                      aria-expanded={isExpanded}
                      className="flex w-full items-center justify-between gap-2 text-xs"
                    >
                      <span className="flex min-w-0 items-center gap-1.5">
                        <span className="w-3 shrink-0 text-muted-text" aria-hidden="true">
                          {isExpanded ? '−' : '+'}
                        </span>
                        <span className="truncate font-medium text-foreground">{name}</span>
                        {item.code ? (
                          <span className="shrink-0 font-mono text-[10px] text-muted-text">{item.code}</span>
                        ) : null}
                      </span>
                      <span
                        className={`shrink-0 font-mono font-medium ${
                          (latest ?? 0) >= 0 ? 'text-success' : 'text-danger'
                        }`}
                      >
                        {formatYi(latest)}
                      </span>
                    </button>

                    {isExpanded ? (
                      stocks.length > 0 ? (
                        <ul className="mt-1.5 space-y-1">
                          {stocks.map((stock) => (
                            <li
                              key={`${name}-${stock.code ?? stock.name}`}
                              className="flex items-center justify-between gap-2 pl-4 text-xs"
                            >
                              <span className="flex min-w-0 items-center gap-1.5">
                                <span className="truncate text-secondary-text">{stock.name}</span>
                                <span className="shrink-0 font-mono text-[10px] text-muted-text">{stock.code}</span>
                              </span>
                              <span className="flex shrink-0 items-center gap-3">
                                <span
                                  className={`w-14 text-right font-mono ${
                                    (stock.changePct ?? 0) >= 0 ? 'text-success' : 'text-danger'
                                  }`}
                                >
                                  {formatPct(stock.changePct ?? null)}
                                </span>
                                <span
                                  className={`w-16 text-right font-mono font-medium ${
                                    (stock.netInflow ?? 0) >= 0 ? 'text-success' : 'text-danger'
                                  }`}
                                >
                                  {formatYi(stock.netInflow ?? null)}
                                </span>
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="mt-1 pl-4 text-xs text-muted-text">{text.noTopStocks}</p>
                      )
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}

        {resolved.warnings && resolved.warnings.length > 0 ? (
          <p className="mt-3 text-xs text-warning">{resolved.warnings.join(' · ')}</p>
        ) : null}
      </Card>
    </div>
  );
};

export default SectorFundFlowCard;
