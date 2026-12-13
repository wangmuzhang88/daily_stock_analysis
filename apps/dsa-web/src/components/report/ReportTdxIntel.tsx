import type React from 'react';
import { useState } from 'react';
import type { ReportLanguage, TdxIntelItem, TdxIntelPayload } from '../../types/analysis';
import { Card } from '../common';
import { DashboardPanelHeader } from '../dashboard';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportTdxIntelProps {
  intel?: TdxIntelPayload | null;
  language?: ReportLanguage;
}

const formatPublishedAt = (value?: string | null): string => {
  const text = (value || '').trim();
  const match = text.match(/^\d{4}-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (match) {
    return `${match[1]}-${match[2]} ${match[3]}:${match[4]}`;
  }
  return text;
};

const formatWindowDate = (value?: string | null): string => {
  const text = (value || '').trim();
  return /^\d{8}$/.test(text)
    ? `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`
    : text;
};

const renderItems = (items: TdxIntelItem[], openLinkLabel: string) => (
  <div className="space-y-3 text-left">
    {items.map((item, index) => {
      const published = formatPublishedAt(item.publishedAt);
      const meta = [published, (item.source || '').trim()].filter(Boolean).join(' · ');
      return (
        <div key={`${item.title}-${index}`} className="home-subpanel home-news-item p-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex-1 min-w-0 text-left">
              <p className="home-news-title text-sm font-medium leading-6 text-foreground text-left">
                {item.title}
              </p>
              {meta && (
                <p className="mt-1 text-xs text-muted-text">{meta}</p>
              )}
              {item.summary && (
                <p className="home-news-snippet mt-2 text-sm leading-6 text-secondary-text text-left overflow-hidden [display:-webkit-box] [-webkit-line-clamp:3] [-webkit-box-orient:vertical]">
                  {item.summary}
                </p>
              )}
            </div>
            {item.url && (
              <a
                href={item.url}
                target="_blank"
                rel="noopener noreferrer"
                className="home-accent-pill-link shrink-0 whitespace-nowrap px-2.5 py-1 text-xs"
                aria-label={openLinkLabel}
              >
                {openLinkLabel}
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M14 3h7m0 0v7m0-7L10 14"
                  />
                </svg>
              </a>
            )}
          </div>
        </div>
      );
    })}
  </div>
);

/**
 * 通达信资讯卡片 - 只读展示本次分析实际注入的新闻 / 券商研报。
 * 无数据时不渲染，默认折叠。
 */
export const ReportTdxIntel: React.FC<ReportTdxIntelProps> = ({ intel, language = 'zh' }) => {
  const reportLanguage = normalizeReportLanguage(language);
  const text = getReportText(reportLanguage);
  const [expanded, setExpanded] = useState(false);

  const news = Array.isArray(intel?.news) ? intel.news : [];
  const reports = Array.isArray(intel?.reports) ? intel.reports : [];

  if (!intel || (news.length === 0 && reports.length === 0)) {
    return null;
  }

  const summary = `${text.tdxIntelNews} ${news.length} · ${text.tdxIntelReports} ${reports.length}`;
  const windowBegin = formatWindowDate(intel.window?.beginDate);
  const windowEnd = formatWindowDate(intel.window?.endDate);
  const windowText = windowBegin && windowEnd ? `${windowBegin} ~ ${windowEnd}` : '';

  return (
    <Card variant="bordered" padding="md" className="home-panel-card">
      <DashboardPanelHeader
        eyebrow={text.newsFeed}
        title={text.tdxIntel}
        actions={(
          <span className="home-accent-chip px-2 py-0.5 text-xs text-muted-text">
            {intel.source || 'TDX'}
          </span>
        )}
      />

      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        className="home-surface-button home-trace-toggle flex w-full items-center justify-between rounded-lg p-2.5"
      >
        <span className="text-xs text-foreground">{summary}</span>
        <svg
          className={`w-3.5 h-3.5 text-muted-text transition-transform ${expanded ? 'rotate-180' : ''}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
        </svg>
      </button>

      {expanded && (
        <div className="mt-3 animate-fade-in space-y-4">
          {news.length > 0 && (
            <div>
              <p className="mb-2 text-xs text-muted-text">{text.tdxIntelNews}</p>
              {renderItems(news, text.openLink)}
            </div>
          )}
          {reports.length > 0 && (
            <div>
              <p className="mb-2 text-xs text-muted-text">{text.tdxIntelReports}</p>
              {renderItems(reports, text.openLink)}
            </div>
          )}
          {windowText && (
            <p className="text-xs text-muted-text">
              {`${text.tdxIntelWindow} ${windowText}`}
            </p>
          )}
        </div>
      )}
    </Card>
  );
};
