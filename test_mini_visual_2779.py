import unittest,time
import google_visual as v
import google_weekly as w

class Visual(unittest.TestCase):
    def test_all_layouts_and_chart_free(self):
        a,b='2026-12-01','2026-12-07'
        cats={'ARS':['Продукты'],'USD':['Транспорт'],'EUR':['Прочее']}
        records=[dict(currency=cc,amount_minor=amount,category=cat,day_key=a,uid=str(i),note='test') for i,(cc,amount,cat) in enumerate([('ARS',-40000,'Продукты'),('ARS',100000,''),('USD',-300,'Транспорт'),('EUR',-100,'Прочее')])]
        data=(set(cats),{'ARS':1000,'USD':5,'EUR':10},cats,records)
        for style in range(1,21):
            with self.subTest(style=style):
                args=(data,a,b,style,{},2,(1500,'',time.time()),True)
                charts=[]
                if style in (8,9):rows,charts=v.chart_rows(*args)
                elif style>=10:rows=v.register_rows(*args)
                else:rows=v.build_rows(*args)
                if style in v.EXTENDED_STYLES:rows,charts=v.extended_charts(rows,True,style!=20)
                key,title=v.identity('1','custom',a,b,style)
                req=v.requests(100,title,key,rows,style,False,charts,scale=True)['requests']
                self.assertTrue(req)
                self.assertIn('Тест '+str(style),title)
                if style==20:
                    self.assertFalse(any('addChart' in r for r in req))
                    self.assertTrue(any('detail_EUR'==kind for kind,_ in rows))
                    self.assertTrue(any('updateBorders' in r for r in req))
