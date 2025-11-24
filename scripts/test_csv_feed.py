import backtrader as bt
import os

class PrintBarsStrategy(bt.Strategy):
    def next(self):
        dt = self.datas[0].datetime.datetime(0)
        print(f"{dt} O:{self.datas[0].open[0]} H:{self.datas[0].high[0]} L:{self.datas[0].low[0]} C:{self.datas[0].close[0]} V:{self.datas[0].volume[0]}")

if __name__ == "__main__":
    cerebro = bt.Cerebro()
    data_path = os.path.join(os.path.dirname(__file__), '..', 'data', 'aapl_hourly_equities_2024.csv')
    data = bt.feeds.GenericCSVData(
        dataname=data_path,
        dtformat='%Y-%m-%d %H:%M:%S',
        timeframe=bt.TimeFrame.Minutes,
        compression=60,
        openinterest=-1,
        datetime=0, open=1, high=2, low=3, close=4, volume=5,
        header=True,
        nullvalue=0.0,
        name='AAPL',
    )
    cerebro.adddata(data)
    cerebro.addstrategy(PrintBarsStrategy)
    cerebro.run()
