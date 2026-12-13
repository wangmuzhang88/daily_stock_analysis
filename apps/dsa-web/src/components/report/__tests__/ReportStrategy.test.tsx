import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { alertsApi } from '../../../api/alerts';
import { ReportStrategy } from '../ReportStrategy';

vi.mock('../../../api/alerts', () => ({
  alertsApi: {
    listRules: vi.fn(),
    createRule: vi.fn(),
  },
}));

const mockedListRules = vi.mocked(alertsApi.listRules);
const mockedCreateRule = vi.mocked(alertsApi.createRule);

const strategy = {
  idealBuy: '1680.00',
  secondaryBuy: '1700',
  stopLoss: '1600',
  takeProfit: '1850',
};

describe('ReportStrategy add-to-alerts', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedListRules.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 200 });
    mockedCreateRule.mockResolvedValue({
      id: 1,
      name: 'rule',
      targetScope: 'single_symbol',
      target: '600519',
      alertType: 'price_cross',
      parameters: {},
      severity: 'info',
      enabled: true,
      source: 'database',
    });
  });

  it('creates one price_cross rule per numeric level', async () => {
    render(<ReportStrategy strategy={strategy} stockCode="600519" stockName="贵州茅台" />);

    fireEvent.click(screen.getByRole('button', { name: '一键加入预警' }));
    expect(screen.getByText('加入预警')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    await waitFor(() => expect(mockedCreateRule).toHaveBeenCalledTimes(4));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      target: '600519',
      alertType: 'price_cross',
      parameters: { direction: 'below', price: 1680 },
    }));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      parameters: { direction: 'above', price: 1850 },
    }));
    expect(await screen.findByRole('status')).toHaveTextContent('已创建 4');
  });

  it('skips levels that already exist for the stock', async () => {
    mockedListRules.mockResolvedValue({
      items: [{
        id: 9,
        name: 'existing',
        targetScope: 'single_symbol',
        target: '600519',
        alertType: 'price_cross',
        parameters: { direction: 'below', price: 1680 },
        severity: 'info',
        enabled: true,
        source: 'database',
      }],
      total: 1,
      page: 1,
      pageSize: 200,
    });

    render(<ReportStrategy strategy={strategy} stockCode="600519" stockName="贵州茅台" />);
    fireEvent.click(screen.getByRole('button', { name: '一键加入预警' }));
    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    await waitFor(() => expect(mockedCreateRule).toHaveBeenCalledTimes(3));
    expect(await screen.findByRole('status')).toHaveTextContent('已创建 3');
    expect(screen.getByRole('status')).toHaveTextContent('已存在跳过 1');
  });

  it('extracts prices from narrative levels instead of condition thresholds', async () => {
    render(
      <ReportStrategy
        strategy={{
          idealBuy: '回踩1455-1465（MA5 1463/MA10 1461.5密集支撑区）分笔低吸',
          secondaryBuy: '放量（量比>1.3）有效突破1489.09并收于其上方，目标1500-1520',
          stopLoss: '1440（MA20 1450.89下方约0.75%）',
          takeProfit: '第一目标1489.09（60日高点），第二目标1520-1560',
        }}
        stockCode="600519"
        stockName="贵州茅台"
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '一键加入预警' }));
    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    await waitFor(() => expect(mockedCreateRule).toHaveBeenCalledTimes(4));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      parameters: { direction: 'below', price: 1455 },
    }));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      parameters: { direction: 'below', price: 1489.09 },
    }));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      parameters: { direction: 'below', price: 1440 },
    }));
    expect(mockedCreateRule).toHaveBeenCalledWith(expect.objectContaining({
      parameters: { direction: 'above', price: 1489.09 },
    }));
  });

  it('disables the action when no numeric level is available', () => {
    render(
      <ReportStrategy
        strategy={{ idealBuy: '待回调确认', stopLoss: '' }}
        stockCode="600519"
        stockName="贵州茅台"
      />,
    );

    expect(screen.getByRole('button', { name: '一键加入预警' })).toBeDisabled();
  });
});
