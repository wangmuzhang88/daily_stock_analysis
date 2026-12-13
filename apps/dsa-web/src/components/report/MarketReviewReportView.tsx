import type React from 'react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { BarChart3, Clipboard, FileText, Gauge, Layers, ShieldAlert, TrendingUp, WalletCards, Workflow } from 'lucide-react';
import { historyApi } from '../../api/history';
import { formatUiText, UI_TEXT } from '../../i18n/uiText';
import type {
  AnalysisReport,
  MarketReviewPayload,
  MarketReviewPayloadSection,
  ReportLanguage,
  RetailSentimentEtfItem,
  RetailSentimentPayload,
} from '../../types/analysis';
import { markdownToPlainText } from '../../utils/markdown';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { Card } from '../common';
import { Tooltip } from '../common/Tooltip';
import { ReportMarkdownBody } from './ReportMarkdownBody';
import { PriorAnalysisEvaluationCard } from './PriorAnalysisEvaluationCard';
import { SectorFundFlowCard } from './SectorFundFlowCard';
import { ShareImageButton } from './ShareImageButton';

interface MarketReviewReportViewProps {
  report?: AnalysisReport;
  recordId?: number;
  content?: string;
  payload?: MarketReviewPayload | null;
  reportLanguage?: ReportLanguage;
  className?: string;
  onOpenRunFlow?: (recordId: number) => void;
}

type CopyType = 'markdown' | 'text';
type LoadedMarkdown = {
  recordId: number;
  content: string;
};
type LoadError = {
  recordId: number;
  message: string;
};
type MarketReviewSection = {
  id: string;
  title: string;
  content: string;
  icon: typeof FileText;
};
type StructuredMarketData = {
  id: string;
  title?: string;
  breadth?: MarketReviewPayload['breadth'];
  indices: NonNullable<MarketReviewPayload['indices']>;
  sectors?: MarketReviewPayload['sectors'];
  concepts?: MarketReviewPayload['concepts'];
};

const isMarketReviewPayload = (value: unknown): value is MarketReviewPayload =>
  Boolean(value && typeof value === 'object');

const TOP_HEADING_PATTERN = /^\s*#\s+(.+?)\s*(?:\n+|$)/;
const SECTION_HEADING_PATTERN = /^(#{2,3})\s+(.+?)\s*$/gm;

const normalizeHeading = (value: string): string =>
  value.trim().replace(/\s+/g, ' ').toLowerCase();

const stripTopHeading = (markdown: string, title?: string): string => {
  const match = markdown.match(TOP_HEADING_PATTERN);
  if (!match) {
    return markdown.trim();
  }

  const heading = normalizeHeading(match[1]);
  const reportTitle = normalizeHeading(title || '');
  const genericTitles = new Set([
    'market review',
    '大盘复盘',
    '大盘复盘详情',
    'a股市场复盘',
    'a 股市场复盘',
  ]);

  if (heading === reportTitle || genericTitles.has(heading)) {
    return markdown.slice(match[0].length).trim();
  }

  return markdown.trim();
};

const getSectionIcon = (title: string): typeof FileText => {
  const normalized = normalizeHeading(title);
  if (/指数|index|overview|大盘/.test(normalized)) {
    return BarChart3;
  }
  if (/情绪|赚钱|sentiment|breadth|temperature/.test(normalized)) {
    return Gauge;
  }
  if (/行业|板块|主题|轮动|sector|theme|rotation/.test(normalized)) {
    return TrendingUp;
  }
  if (/资金|成交|量能|flow|turnover|volume|capital/.test(normalized)) {
    return WalletCards;
  }
  if (/风险|机会|观察|risk|watch|next/.test(normalized)) {
    return ShieldAlert;
  }
  return FileText;
};

const splitMarketReviewSections = (markdown: string): MarketReviewSection[] => {
  const matches = Array.from(markdown.matchAll(SECTION_HEADING_PATTERN));
  if (matches.length === 0) {
    return [{
      id: 'full-review',
      title: '复盘正文',
      content: markdown,
      icon: FileText,
    }];
  }

  const intro = markdown.slice(0, matches[0].index).trim();
  const sections: MarketReviewSection[] = intro
    ? [{
        id: 'overview',
        title: '复盘概览',
        content: intro,
        icon: FileText,
      }]
    : [];

  matches.forEach((match, index) => {
    const start = (match.index ?? 0) + match[0].length;
    const end = index + 1 < matches.length ? matches[index + 1].index ?? markdown.length : markdown.length;
    const title = match[2].trim();
    const content = markdown.slice(start, end).trim();
    if (!content) {
      return;
    }
    sections.push({
      id: `${index}-${normalizeHeading(title).replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '-').replace(/^-|-$/g, '') || 'section'}`,
      title,
      content,
      icon: getSectionIcon(title),
    });
  });

  return sections;
};

const getPayloadSections = (payload?: MarketReviewPayload | null): MarketReviewSection[] => {
  if (!payload) {
    return [];
  }

  if (payload.markets) {
    return Object.entries(payload.markets).flatMap(([region, marketPayload]) => {
      const marketTitle = marketPayload.title || region.toUpperCase();
      return getPayloadSections(marketPayload).map((section) => ({
        ...section,
        id: `${region}-${section.id}`,
        title: `${marketTitle} / ${section.title}`,
      }));
    });
  }

  const payloadTitle = normalizeHeading(payload.title || '');
  return (payload.sections || [])
    .filter((section: MarketReviewPayloadSection) => section.markdown?.trim())
    .filter((section: MarketReviewPayloadSection) => normalizeHeading(section.title || '') !== payloadTitle)
    .map((section, index) => ({
      id: `${section.key || index}-${normalizeHeading(section.title).replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '-') || 'section'}`,
      title: section.title || 'Review',
      content: section.markdown,
      icon: getSectionIcon(section.title || ''),
    }));
};

const hasRankingRows = (rankings?: MarketReviewPayload['sectors']): boolean =>
  Boolean(rankings?.top?.length || rankings?.bottom?.length);

const hasStructuredMarketData = (payload?: MarketReviewPayload | null): boolean =>
  Boolean(payload?.breadth || payload?.indices?.length || hasRankingRows(payload?.sectors) || hasRankingRows(payload?.concepts));

const getStructuredMarketData = (payload?: MarketReviewPayload | null): StructuredMarketData[] => {
  if (!payload) {
    return [];
  }

  if (payload.markets) {
    return Object.entries(payload.markets)
      .filter(([, marketPayload]) => hasStructuredMarketData(marketPayload))
      .map(([region, marketPayload]) => ({
        id: region,
        title: marketPayload.title || region.toUpperCase(),
        breadth: marketPayload.breadth,
        indices: marketPayload.indices || [],
        sectors: marketPayload.sectors,
        concepts: marketPayload.concepts,
      }));
  }

  if (!hasStructuredMarketData(payload)) {
    return [];
  }

  return [{
    id: payload.region || 'market',
    title: payload.title,
    breadth: payload.breadth,
    indices: payload.indices || [],
    sectors: payload.sectors,
    concepts: payload.concepts,
  }];
};

const coerceFiniteNumber = (value: unknown): number | null => {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null;
  }

  if (typeof value === 'string' && value.trim()) {
    const normalizedValue = value.trim().replace(/,/g, '');
    const numericText = normalizedValue.endsWith('%')
      ? normalizedValue.slice(0, -1).trim()
      : normalizedValue;
    const parsed = Number(numericText);
    return Number.isFinite(parsed) ? parsed : null;
  }

  return null;
};

const formatMarketNumber = (value: unknown, options?: { zeroAsMissing?: boolean }): string => {
  const numericValue = coerceFiniteNumber(value);
  if (numericValue === null || (options?.zeroAsMissing && numericValue === 0)) {
    return '-';
  }
  return numericValue.toFixed(2);
};

const formatMarketCount = (value: unknown): string => {
  const numericValue = coerceFiniteNumber(value);
  return numericValue === null ? '-' : numericValue.toFixed(0);
};

const formatMarketAmount = (value: unknown, unit?: string): string => {
  const formattedValue = formatMarketNumber(value);
  if (formattedValue === '-') {
    return '-';
  }
  return unit ? `${formattedValue} ${unit}` : formattedValue;
};

const formatMarketPercent = (value: unknown): string => {
  const formattedValue = formatMarketNumber(value);
  return formattedValue === '-' ? '-' : `${formattedValue}%`;
};

const formatMarketHighLow = (high: unknown, low: unknown): string => {
  const highText = formatMarketNumber(high, { zeroAsMissing: true });
  const lowText = formatMarketNumber(low, { zeroAsMissing: true });
  return highText === '-' && lowText === '-' ? '-' : `${highText} / ${lowText}`;
};

const MARKET_REVIEW_TEXT: Record<ReportLanguage, {
  reviewSummary: string;
  noReviewSummary: string;
  noSentimentScore: string;
  retailSentimentTitle: string;
  retailSentimentAttention: string;
  retailSentimentExtremity: string;
  retailSentimentBuy: string;
  retailSentimentSell: string;
  retailSentimentRatio: string;
  retailSentimentEtf: string;
  retailSentimentSource: string;
  retailSentimentLevels: Record<string, { label: string; advice: string }>;
  rotationAndFunds: string;
  noRotationView: string;
  riskAndWatch: string;
  noRiskWatch: string;
  structuredMarketData: string;
  noBreadthData: string;
  advancers: string;
  decliners: string;
  limitUpDown: string;
  turnover: string;
  index: string;
  last: string;
  change: string;
  highLow: string;
  industryBoards: string;
  conceptBoards: string;
  leading: string;
  lagging: string;
}> = {
  zh: {
    reviewSummary: '复盘摘要',
    noReviewSummary: '暂无摘要',
    noSentimentScore: '暂无评分',
    retailSentimentTitle: '散户情绪指数',
    retailSentimentAttention: '关注度',
    retailSentimentExtremity: '极端度',
    retailSentimentBuy: '买入指数',
    retailSentimentSell: '卖出指数',
    retailSentimentRatio: '买卖比',
    retailSentimentEtf: 'ETF 分项',
    retailSentimentSource: '数据来源',
    retailSentimentLevels: {
      extreme_fear: { label: '极度悲观', advice: '情绪极度悲观，通常对应恐慌抛售区，可关注分批左侧机会，但不抢反弹。' },
      fear: { label: '悲观', advice: '情绪偏冷，等待企稳信号后分批布局，避免一次性重仓。' },
      neutral: { label: '中性', advice: '情绪中性，跟随量价与主线强弱操作，不做情绪博弈。' },
      greedy: { label: '乐观', advice: '情绪偏热，注意兑现节奏，不追高。' },
      extreme_greed: { label: '极度乐观', advice: '情绪过热，防范情绪顶与高位分歧，优先降低仓位与杠杆。' },
    },
    rotationAndFunds: '轮动与资金',
    noRotationView: '暂无轮动观点',
    riskAndWatch: '风险与观察',
    noRiskWatch: '暂无观察重点',
    structuredMarketData: '结构化大盘数据',
    noBreadthData: '暂无数据',
    advancers: '上涨家数',
    decliners: '下跌家数',
    limitUpDown: '涨停/跌停',
    turnover: '成交额',
    index: '指数',
    last: '最新',
    change: '涨跌幅',
    highLow: '高/低',
    industryBoards: '行业板块',
    conceptBoards: '概念板块',
    leading: '领涨',
    lagging: '领跌',
  },
  en: {
    reviewSummary: 'Review Summary',
    noReviewSummary: 'No review summary yet',
    noSentimentScore: 'No score yet',
    retailSentimentTitle: 'Retail Sentiment Index',
    retailSentimentAttention: 'Attention',
    retailSentimentExtremity: 'Extremity',
    retailSentimentBuy: 'Buy index',
    retailSentimentSell: 'Sell index',
    retailSentimentRatio: 'Buy/Sell',
    retailSentimentEtf: 'ETF breakdown',
    retailSentimentSource: 'Source',
    retailSentimentLevels: {
      extreme_fear: { label: 'Extreme fear', advice: 'Crowd sentiment is washed out; watch for staged entries but do not front-run a bounce.' },
      fear: { label: 'Fear', advice: 'Sentiment is cold; wait for stabilization and scale in gradually.' },
      neutral: { label: 'Neutral', advice: 'Sentiment is balanced; follow price action and leading themes instead of betting on mood.' },
      greedy: { label: 'Greed', advice: 'Sentiment is warm; take profits into strength and avoid chasing.' },
      extreme_greed: { label: 'Extreme greed', advice: 'Sentiment is overheated; guard against a sentiment top and cut leverage.' },
    },
    rotationAndFunds: 'Rotation & Funds',
    noRotationView: 'No rotation view yet',
    riskAndWatch: 'Risks & Watchlist',
    noRiskWatch: 'No key observations yet',
    structuredMarketData: 'Structured Market Data',
    noBreadthData: 'No data',
    advancers: 'Advancers',
    decliners: 'Decliners',
    limitUpDown: 'Limit Up/Down',
    turnover: 'Turnover',
    index: 'Index',
    last: 'Last',
    change: 'Change',
    highLow: 'High/Low',
    industryBoards: 'Industry Sectors',
    conceptBoards: 'Concept Themes',
    leading: 'Leading',
    lagging: 'Lagging',
  },
  ko: {
    reviewSummary: '리뷰 요약',
    noReviewSummary: '요약 없음',
    noSentimentScore: '점수 없음',
    retailSentimentTitle: '개인 투자자 심리 지수',
    retailSentimentAttention: '관심도',
    retailSentimentExtremity: '극단성',
    retailSentimentBuy: '매수 지수',
    retailSentimentSell: '매도 지수',
    retailSentimentRatio: '매수/매도',
    retailSentimentEtf: 'ETF 구성',
    retailSentimentSource: '데이터 출처',
    retailSentimentLevels: {
      extreme_fear: { label: '극도 비관', advice: '심리가 극도로 위축된 구간으로, 분할 매수 관점에서 관찰하되 반등을 앞서 매수하지 않습니다.' },
      fear: { label: '비관', advice: '심리가 차가운 구간으로, 안정 신호를 확인한 뒤 분할 접근합니다.' },
      neutral: { label: '중립', advice: '심리가 중립이므로 가격과 주도 테마 흐름을 따릅니다.' },
      greedy: { label: '낙관', advice: '심리가 과열되는 구간으로, 이익 실현 속도를 조절하고 추격 매수를 피합니다.' },
      extreme_greed: { label: '극도 낙관', advice: '심리가 과열된 구간으로, 심리 고점과 레버리지 축소를 우선합니다.' },
    },
    rotationAndFunds: '순환과 자금',
    noRotationView: '순환 관점 없음',
    riskAndWatch: '리스크와 관찰',
    noRiskWatch: '관찰 포인트 없음',
    structuredMarketData: '구조화 시장 데이터',
    noBreadthData: '데이터 없음',
    advancers: '상승 종목 수',
    decliners: '하락 종목 수',
    limitUpDown: '상한가/하한가',
    turnover: '거래대금',
    index: '지수',
    last: '현재',
    change: '등락률',
    highLow: '고가/저가',
    industryBoards: '업종 섹터',
    conceptBoards: '테마 섹터',
    leading: '강세',
    lagging: '약세',
  },
};

const formatRankingChange = (value: unknown): string => {
  const numeric = typeof value === 'number' ? value : Number(String(value ?? '').replace(/%$/, ''));
  if (!Number.isFinite(numeric)) {
    return '-';
  }
  const sign = numeric > 0 ? '+' : '';
  return `${sign}${numeric.toFixed(2)}%`;
};

const SENTIMENT_LEVEL_KEYS = ['extreme_fear', 'fear', 'neutral', 'greedy', 'extreme_greed'] as const;

const SENTIMENT_SEGMENT_CLASS: Record<string, string> = {
  extreme_fear: 'bg-primary/15',
  fear: 'bg-primary/30',
  neutral: 'bg-primary/45',
  greedy: 'bg-primary/65',
  extreme_greed: 'bg-primary/85',
};

const SENTIMENT_LEVEL_CLASS: Record<string, string> = {
  extreme_fear: 'bg-danger/10 text-danger',
  fear: 'bg-warning/10 text-warning',
  neutral: 'bg-muted-text/10 text-muted-text',
  greedy: 'bg-primary/10 text-primary',
  extreme_greed: 'bg-danger/10 text-danger',
};

type RawRecord = Record<string, unknown>;

const asRawRecord = (value: unknown): RawRecord | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as RawRecord : null;

const pickSentimentText = (source: RawRecord, ...keys: string[]): string | undefined => {
  for (const key of keys) {
    const value = source[key];
    if (typeof value === 'string' && value.trim()) {
      return value.trim();
    }
  }
  return undefined;
};

const pickSentimentNumber = (source: RawRecord, ...keys: string[]): number | null => {
  for (const key of keys) {
    const value = coerceFiniteNumber(source[key]);
    if (value !== null) {
      return value;
    }
  }
  return null;
};

const normalizeRetailSentiment = (raw: RawRecord): RetailSentimentPayload => {
  const components = asRawRecord(raw.components) ?? {};
  const etfItems = Array.isArray(raw.etfItems) ? raw.etfItems : Array.isArray(raw.etf_items) ? raw.etf_items : [];
  const warnings = Array.isArray(raw.warnings) ? raw.warnings : [];

  const toEtfItem = (value: unknown): RetailSentimentEtfItem | null => {
    const item = asRawRecord(value);
    if (!item || typeof item.code !== 'string' || !item.code) {
      return null;
    }
    return {
      code: item.code,
      name: typeof item.name === 'string' ? item.name : undefined,
      changePct: pickSentimentNumber(item, 'changePct', 'change_pct'),
      status: typeof item.status === 'string' ? item.status : undefined,
    };
  };

  return {
    status: typeof raw.status === 'string' ? raw.status : undefined,
    index: pickSentimentNumber(raw, 'index'),
    levelCode: pickSentimentText(raw, 'levelCode', 'level_code'),
    levelLabel: pickSentimentText(raw, 'levelLabel', 'level_label'),
    adviceCode: pickSentimentText(raw, 'adviceCode', 'advice_code'),
    adviceLabel: pickSentimentText(raw, 'adviceLabel', 'advice_label'),
    attentionScore: pickSentimentNumber(raw, 'attentionScore', 'attention_score'),
    extremityScore: pickSentimentNumber(raw, 'extremityScore', 'extremity_score'),
    buyIndex: pickSentimentNumber(raw, 'buyIndex', 'buy_index'),
    sellIndex: pickSentimentNumber(raw, 'sellIndex', 'sell_index'),
    buySellRatio: pickSentimentNumber(raw, 'buySellRatio', 'buy_sell_ratio'),
    components: {
      hotChangeMean: pickSentimentNumber(components, 'hotChangeMean', 'hot_change_mean'),
      hotUpRatio: pickSentimentNumber(components, 'hotUpRatio', 'hot_up_ratio'),
      hotStockCount: pickSentimentNumber(components, 'hotStockCount', 'hot_stock_count'),
    },
    etfItems: etfItems
      .map(toEtfItem)
      .filter((item): item is RetailSentimentEtfItem => item !== null),
    source: pickSentimentText(raw, 'source'),
    asOf: pickSentimentText(raw, 'asOf', 'as_of'),
    warnings: warnings.filter((item): item is string => typeof item === 'string' && item.trim().length > 0),
  };
};

const resolveRetailSentiment = (payload?: MarketReviewPayload | null): RetailSentimentPayload | null => {
  if (!payload) {
    return null;
  }

  const scoped = payload.markets?.cn ?? payload.markets?.CN ?? payload;
  const raw = asRawRecord(scoped.retailSentimentIndex)
    ?? asRawRecord((scoped as RawRecord).retail_sentiment_index);
  if (!raw) {
    return null;
  }

  const normalized = normalizeRetailSentiment(raw);
  return normalized.index === null ? null : normalized;
};

export const MarketReviewReportView: React.FC<MarketReviewReportViewProps> = ({
  report,
  recordId,
  content: providedContent,
  payload: providedPayload,
  reportLanguage = 'zh',
  className = '',
  onOpenRunFlow,
}) => {
  const normalizedReportLanguage = normalizeReportLanguage(reportLanguage);
  const text = getReportText(normalizedReportLanguage);
  const runFlowText = UI_TEXT[normalizedReportLanguage === 'ko' ? 'en' : normalizedReportLanguage];
  const marketReviewText = MARKET_REVIEW_TEXT[normalizedReportLanguage];
  const [loadedMarkdown, setLoadedMarkdown] = useState<LoadedMarkdown | null>(null);
  const [loadError, setLoadError] = useState<LoadError | null>(null);
  const [copiedType, setCopiedType] = useState<CopyType | null>(null);
  const summary = report?.summary;
  const meta = report?.meta;
  const contextPayload = report?.details?.contextSnapshot?.marketReviewPayload;
  const contextSnapshot = report?.details?.contextSnapshot;
  const marketReviewPayload = providedPayload ?? (isMarketReviewPayload(contextPayload) ? contextPayload : null);
  const loadedContent = loadedMarkdown && loadedMarkdown.recordId === recordId ? loadedMarkdown.content : '';
  const content = providedContent ?? marketReviewPayload?.markdownReport ?? loadedContent;
  const error = loadError && loadError.recordId === recordId ? loadError.message : null;
  const hasStructuredContent = Boolean(marketReviewPayload?.sections?.length || marketReviewPayload?.markets);
  const isLoading = Boolean(recordId && !providedContent && !hasStructuredContent && loadedMarkdown?.recordId !== recordId && !error);
  const displayTitle = marketReviewPayload?.rootTitle || marketReviewPayload?.title || meta?.stockName || 'Market Review';
  const structuredContent = useMemo(
    () => stripTopHeading(content, displayTitle),
    [content, displayTitle],
  );
  const sections = useMemo(
    () => {
      const payloadSections = getPayloadSections(marketReviewPayload);
      return payloadSections.length > 0 ? payloadSections : splitMarketReviewSections(structuredContent);
    },
    [marketReviewPayload, structuredContent],
  );
  const structuredMarketData = useMemo(
    () => getStructuredMarketData(marketReviewPayload),
    [marketReviewPayload],
  );
  const showStructuredMarketTitles = Boolean(marketReviewPayload?.markets);
  const retailSentiment = useMemo(
    () => resolveRetailSentiment(marketReviewPayload),
    [marketReviewPayload],
  );
  const retailSentimentView = useMemo(() => {
    if (!retailSentiment) {
      return null;
    }
    const levelKey = retailSentiment.levelCode && marketReviewText.retailSentimentLevels[retailSentiment.levelCode]
      ? retailSentiment.levelCode
      : 'neutral';
    const levelText = marketReviewText.retailSentimentLevels[levelKey];
    return {
      levelKey,
      levelLabel: levelText?.label ?? retailSentiment.levelLabel ?? levelKey,
      advice: levelText?.advice ?? retailSentiment.adviceLabel ?? '',
    };
  }, [marketReviewText, retailSentiment]);
  const sectorFundFlowPayload = marketReviewPayload?.markets?.cn
    ?? marketReviewPayload?.markets?.CN
    ?? marketReviewPayload;
  const canOpenRunFlow = recordId !== undefined && onOpenRunFlow;

  useEffect(() => {
    if (!recordId || providedContent || hasStructuredContent) {
      return undefined;
    }

    let isMounted = true;

    historyApi.getMarkdown(recordId)
      .then((markdownContent) => {
        if (isMounted) {
          setLoadedMarkdown({ recordId, content: markdownContent });
          setLoadError(null);
        }
      })
      .catch((err: unknown) => {
        if (isMounted) {
          setLoadError({
            recordId,
            message: err instanceof Error ? err.message : text.loadReportFailed,
          });
        }
      });

    return () => {
      isMounted = false;
    };
  }, [hasStructuredContent, providedContent, recordId, text.loadReportFailed]);

  const handleCopy = useCallback(async (type: CopyType) => {
    if (!content) {
      return;
    }
    try {
      const value = type === 'markdown' ? content : markdownToPlainText(content);
      await navigator.clipboard.writeText(value);
      setCopiedType(type);
      window.setTimeout(() => setCopiedType(null), 2000);
    } catch (err) {
      console.error('Copy failed:', err);
    }
  }, [content]);

  const insightCards = useMemo(() => [
    {
      icon: FileText,
      label: marketReviewText.reviewSummary,
      value: summary?.analysisSummary || marketReviewText.noReviewSummary,
    },
    {
      icon: Gauge,
      label: text.marketSentiment,
      value: summary?.sentimentScore !== undefined
        ? `${summary.sentimentScore} / 100`
        : marketReviewText.noSentimentScore,
    },
    {
      icon: Layers,
      label: marketReviewText.rotationAndFunds,
      value: summary?.operationAdvice || marketReviewText.noRotationView,
    },
    {
      icon: ShieldAlert,
      label: marketReviewText.riskAndWatch,
      value: summary?.trendPrediction || marketReviewText.noRiskWatch,
    },
  ], [marketReviewText, summary, text.marketSentiment]);

  return (
    <div className={`animate-fade-in space-y-4 pb-8 ${className}`}>
      <Card variant="gradient" padding="md" className="home-report-hero text-left">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="mb-2 inline-flex items-center gap-2 text-xs font-semibold text-secondary-text">
              <BarChart3 className="h-4 w-4" aria-hidden="true" />
              <span>MARKET REVIEW</span>
            </div>
            <h2 className="text-[26px] font-bold leading-tight text-foreground sm:text-[30px]">
              {displayTitle}
            </h2>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-text">
              {meta?.stockCode ? (
                <span className="home-accent-chip px-2 py-0.5 font-mono">{meta.stockCode}</span>
              ) : null}
              {meta?.createdAt ? <span>{new Date(meta.createdAt).toLocaleString()}</span> : null}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <ShareImageButton
              recordId={recordId}
              reportTitle={displayTitle}
              reportLanguage={reportLanguage}
            />
            {canOpenRunFlow ? (
              <Tooltip content={runFlowText['runFlow.open']}>
                <span className="inline-flex">
                  <button
                    type="button"
                    onClick={() => onOpenRunFlow(recordId)}
                    className="home-surface-button flex h-10 w-10 items-center justify-center rounded-lg text-secondary-text hover:text-foreground"
                    aria-label={formatUiText(runFlowText['runFlow.openHistoryAria'], { recordId })}
                  >
                    <Workflow className="h-5 w-5" aria-hidden="true" />
                  </button>
                </span>
              </Tooltip>
            ) : null}
            <Tooltip content={text.copyMarkdownSource}>
              <span className="inline-flex">
                <button
                  type="button"
                  onClick={() => void handleCopy('markdown')}
                  disabled={isLoading || !content || copiedType !== null}
                  className="home-surface-button flex h-10 w-10 items-center justify-center rounded-lg text-secondary-text hover:text-foreground disabled:opacity-50"
                  aria-label={text.copyMarkdownSource}
                >
                  {copiedType === 'markdown' ? (
                    <svg className="h-5 w-5 text-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                    </svg>
                  ) : (
                    <Clipboard className="h-5 w-5" aria-hidden="true" />
                  )}
                </button>
              </span>
            </Tooltip>
            <Tooltip content={text.copyPlainText}>
              <span className="inline-flex">
                <button
                  type="button"
                  onClick={() => void handleCopy('text')}
                  disabled={isLoading || !content || copiedType !== null}
                  className="home-surface-button flex h-10 w-10 items-center justify-center rounded-lg text-secondary-text hover:text-foreground disabled:opacity-50"
                  aria-label={text.copyPlainText}
                >
                  {copiedType === 'text' ? (
                    <svg className="h-5 w-5 text-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                    </svg>
                  ) : (
                    <FileText className="h-5 w-5" aria-hidden="true" />
                  )}
                </button>
              </span>
            </Tooltip>
          </div>
        </div>
      </Card>

      {summary ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
          {insightCards.map(({ icon: Icon, label, value }) => (
            <Card key={label} variant="bordered" padding="sm" className="home-panel-card text-left">
              <div className="flex items-start gap-3">
                <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <Icon className="h-4 w-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <p className="label-uppercase">{label}</p>
                  <p className="mt-2 line-clamp-4 text-sm leading-6 text-foreground">{value}</p>
                </div>
              </div>
            </Card>
          ))}
        </div>
      ) : null}

      {structuredMarketData.length > 0 ? (
        <Card variant="bordered" padding="md" className="home-panel-card text-left">
          <div className="mb-3 flex items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <BarChart3 className="h-4 w-4" aria-hidden="true" />
            </span>
            <h3 className="text-base font-semibold text-foreground">{marketReviewText.structuredMarketData}</h3>
          </div>
          <div className="space-y-5">
            {structuredMarketData.map((marketData) => (
              <div key={marketData.id} className="space-y-3">
                {showStructuredMarketTitles ? (
                  <h4 className="text-sm font-semibold text-foreground">{marketData.title}</h4>
                ) : null}
                {marketData.breadth ? (
                  <div className="grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
                    <div className="rounded-lg border border-subtle p-3">
                      <p className="label-uppercase">{marketReviewText.advancers}</p>
                      <p className="mt-1 font-semibold text-foreground">
                        {formatMarketCount(marketData.breadth.upCount)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-subtle p-3">
                      <p className="label-uppercase">{marketReviewText.decliners}</p>
                      <p className="mt-1 font-semibold text-foreground">
                        {formatMarketCount(marketData.breadth.downCount)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-subtle p-3">
                      <p className="label-uppercase">{marketReviewText.limitUpDown}</p>
                      <p className="mt-1 font-semibold text-foreground">
                        {formatMarketCount(marketData.breadth.limitUpCount)} /{' '}
                        {formatMarketCount(marketData.breadth.limitDownCount)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-subtle p-3">
                      <p className="label-uppercase">{marketReviewText.turnover}</p>
                      <p className="mt-1 font-semibold text-foreground">
                        {formatMarketAmount(marketData.breadth.totalAmount, marketData.breadth.turnoverUnit)}
                      </p>
                    </div>
                  </div>
                ) : (
                  <p className="text-sm text-secondary-text">{marketReviewText.noBreadthData}</p>
                )}
                {marketData.indices.length > 0 ? (
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-sm">
                      <thead className="text-left text-xs uppercase text-muted-text">
                        <tr>
                          <th className="px-2 py-2">{marketReviewText.index}</th>
                          <th className="px-2 py-2">{marketReviewText.last}</th>
                          <th className="px-2 py-2">{marketReviewText.change}</th>
                          <th className="px-2 py-2">{marketReviewText.highLow}</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-subtle">
                        {marketData.indices.map((index) => (
                          <tr key={index.code || index.name}>
                            <td className="px-2 py-2 font-medium text-foreground">{index.name}</td>
                            <td className="px-2 py-2 text-secondary-text">{formatMarketNumber(index.current)}</td>
                            <td className="px-2 py-2 text-secondary-text">{formatMarketPercent(index.changePct)}</td>
                            <td className="px-2 py-2 text-secondary-text">{formatMarketHighLow(index.high, index.low)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}
                {(() => {
                  const boardTypes = [{
                    key: 'sectors' as const,
                    title: marketReviewText.industryBoards,
                    rankings: marketData.sectors,
                  }, {
                    key: 'concepts' as const,
                    title: marketReviewText.conceptBoards,
                    rankings: marketData.concepts,
                  }].filter(({ rankings }) => hasRankingRows(rankings));
                  if (boardTypes.length === 0) {
                    return null;
                  }
                  const renderPanels = (
                    key: string,
                    title: string,
                    rankings: MarketReviewPayload['sectors'],
                  ) => (['top', 'bottom'] as const).map((side) => {
                    const rows = rankings?.[side] || [];
                    if (rows.length === 0) {
                      return null;
                    }
                    return (
                      <div key={`${key}-${side}`} className="rounded-lg border border-subtle p-3">
                        <div className="mb-2 flex items-center justify-between gap-2">
                          <p className="label-uppercase">{title}</p>
                          <span className="text-xs text-secondary-text">
                            {side === 'top' ? marketReviewText.leading : marketReviewText.lagging}
                          </span>
                        </div>
                        <div className="space-y-1.5">
                          {rows.slice(0, 5).map((item, index) => (
                            <div key={`${item.name}-${index}`} className="flex items-center justify-between gap-3 text-sm">
                              <span className="min-w-0 truncate text-foreground">{item.name}</span>
                              <span className="shrink-0 font-mono text-secondary-text">
                                {formatRankingChange(item.changePct)}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    );
                  });
                  // 两类板块都存在时按 行业|概念 左右并列，节省纵向空间；只有一类时保留 领涨|领跌 横向布局。
                  if (boardTypes.length >= 2) {
                    return (
                      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                        {boardTypes.map(({ key, title, rankings }) => (
                          <div key={key} className="space-y-3">
                            {renderPanels(key, title, rankings)}
                          </div>
                        ))}
                      </div>
                    );
                  }
                  const { key, title, rankings } = boardTypes[0];
                  return (
                    <div key={key} className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      {renderPanels(key, title, rankings)}
                    </div>
                  );
                })()}
              </div>
            ))}
          </div>
        </Card>
      ) : null}

      {retailSentiment && retailSentimentView ? (
        <div data-testid="retail-sentiment-card">
          <Card variant="bordered" padding="md" className="home-panel-card text-left">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <Gauge className="h-4 w-4" aria-hidden="true" />
                </span>
                <h3 className="text-base font-semibold text-foreground">{marketReviewText.retailSentimentTitle}</h3>
                <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${SENTIMENT_LEVEL_CLASS[retailSentimentView.levelKey] ?? SENTIMENT_LEVEL_CLASS.neutral}`}>
                  {retailSentimentView.levelLabel}
                </span>
              </div>
              {retailSentiment.asOf || retailSentiment.source ? (
                <span className="text-xs text-muted-text">
                  {[
                    retailSentiment.asOf ? new Date(retailSentiment.asOf).toLocaleString() : '',
                    retailSentiment.source
                      ? `${marketReviewText.retailSentimentSource}: ${retailSentiment.source}`
                      : '',
                  ].filter(Boolean).join(' · ')}
                </span>
              ) : null}
            </div>

            <div className="flex flex-col gap-4 md:flex-row md:items-end">
              <div className="md:w-56">
                <p className="flex items-end gap-1">
                  <span className="text-4xl font-bold leading-none text-foreground">
                    {(retailSentiment.index ?? 0).toFixed(1)}
                  </span>
                  <span className="pb-1 text-xs text-secondary-text">/100</span>
                </p>
                <p className="mt-2 text-xs text-secondary-text">
                  {marketReviewText.retailSentimentAttention} {formatMarketCount(retailSentiment.attentionScore)}
                  {' · '}
                  {marketReviewText.retailSentimentExtremity} {formatMarketCount(retailSentiment.extremityScore)}
                </p>
              </div>
              <div className="flex-1">
                <div className="flex h-2.5 w-full overflow-hidden rounded-full">
                  {SENTIMENT_LEVEL_KEYS.map((key) => (
                    <span
                      key={key}
                      className={`h-full flex-1 ${SENTIMENT_SEGMENT_CLASS[key] ?? SENTIMENT_SEGMENT_CLASS.neutral}`}
                    />
                  ))}
                </div>
                <div className="relative mt-1 h-4">
                  <span
                    className="absolute top-0 -translate-x-1/2 text-[10px] text-foreground"
                    style={{ left: `${Math.min(100, Math.max(0, retailSentiment.index ?? 0))}%` }}
                    aria-hidden="true"
                  >
                    ▲
                  </span>
                </div>
                <div className="grid grid-cols-5 gap-1 text-center text-[11px] text-muted-text">
                  {SENTIMENT_LEVEL_KEYS.map((key) => (
                    <span key={key} className={key === retailSentimentView.levelKey ? 'font-semibold text-foreground' : ''}>
                      {marketReviewText.retailSentimentLevels[key]?.label ?? key}
                    </span>
                  ))}
                </div>
              </div>
            </div>

            <div className="mt-4 grid grid-cols-2 gap-2 text-sm md:grid-cols-3">
              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase">{marketReviewText.retailSentimentBuy}</p>
                <p className="mt-1 font-semibold text-foreground">{formatMarketCount(retailSentiment.buyIndex)}</p>
              </div>
              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase">{marketReviewText.retailSentimentSell}</p>
                <p className="mt-1 font-semibold text-foreground">{formatMarketCount(retailSentiment.sellIndex)}</p>
              </div>
              <div className="rounded-lg border border-subtle p-3">
                <p className="label-uppercase">{marketReviewText.retailSentimentRatio}</p>
                <p className="mt-1 font-semibold text-foreground">
                  {retailSentiment.buySellRatio === null || retailSentiment.buySellRatio === undefined
                    ? '-'
                    : retailSentiment.buySellRatio.toFixed(2)}
                </p>
              </div>
            </div>

            {retailSentimentView.advice ? (
              <p className="mt-3 rounded-lg bg-primary/5 px-3 py-2 text-sm leading-6 text-foreground">
                {retailSentimentView.advice}
              </p>
            ) : null}

            {retailSentiment.etfItems && retailSentiment.etfItems.length > 0 ? (
              <div className="mt-4">
                <p className="label-uppercase">{marketReviewText.retailSentimentEtf}</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {retailSentiment.etfItems.map((item) => (
                    <span
                      key={item.code}
                      className="inline-flex items-center gap-2 rounded-lg border border-subtle px-2.5 py-1 text-xs text-secondary-text"
                    >
                      <span className="font-medium text-foreground">{item.name || item.code}</span>
                      <span className="font-mono">
                        {item.status === 'ok' ? formatMarketPercent(item.changePct) : '-'}
                      </span>
                    </span>
                  ))}
                </div>
              </div>
            ) : null}

            {retailSentiment.warnings && retailSentiment.warnings.length > 0 ? (
              <p className="mt-3 text-xs text-warning">{retailSentiment.warnings.join(' · ')}</p>
            ) : null}
          </Card>
        </div>
      ) : null}

      {sectorFundFlowPayload ? (
        <SectorFundFlowCard payload={sectorFundFlowPayload} language={normalizedReportLanguage} />
      ) : null}

      <PriorAnalysisEvaluationCard
        evaluation={contextSnapshot?.prevEvaluation}
        recentEvaluations={contextSnapshot?.recentEvaluations}
        language={normalizedReportLanguage}
      />

      {isLoading ? (
        <Card variant="bordered" padding="md" className="home-panel-card text-left">
          <div className="flex h-64 flex-col items-center justify-center">
            <div className="home-spinner h-10 w-10 animate-spin border-[3px]" />
            <p className="mt-4 text-sm text-secondary-text">{text.loadingReport}</p>
          </div>
        </Card>
      ) : error ? (
        <Card variant="bordered" padding="md" className="home-panel-card text-left">
          <div className="flex h-64 flex-col items-center justify-center">
            <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-xl bg-danger/10">
              <ShieldAlert className="h-6 w-6 text-danger" aria-hidden="true" />
            </div>
            <p className="text-sm text-danger">{error}</p>
          </div>
        </Card>
      ) : (
        <div data-testid="market-review-report" className="space-y-4">
          {sections.map(({ id, title, content: sectionContent, icon: Icon }) => (
            <Card key={id} variant="bordered" padding="md" className="home-panel-card text-left">
              <div className="mb-3 flex items-center gap-2">
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <Icon className="h-4 w-4" aria-hidden="true" />
                </span>
                <h3 className="text-base font-semibold text-foreground">{title}</h3>
              </div>
              <ReportMarkdownBody
                content={sectionContent}
                className="market-review-markdown"
              />
            </Card>
          ))}
        </div>
      )}
    </div>
  );
};
