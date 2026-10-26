import unittest
from caio_moe.core import aggregate,enforce_verdict,validate_refs

CFG={'dimensions':[{'id':'a','weight':60},{'id':'b','weight':40}],'minimum_passing_score':80,'conditional_score':65}
class Tests(unittest.TestCase):
    def test_score(self):
        r=[{'expert_id':'x','puntajes':{'a':4,'b':5},'veto_propuesto':{'activo':False}}]
        v=aggregate(r,CFG)
        self.assertEqual(v['puntaje_sobre_100'],88)
        self.assertEqual(enforce_verdict({'veredicto':'revision_sustancial','vetos_ratificados':[]},v,CFG)['veredicto'],'favorable')
    def test_missing(self):
        r=[{'expert_id':'x','puntajes':{'a':3,'b':None},'veto_propuesto':{}}]
        v=aggregate(r,CFG)
        self.assertIsNone(v['puntaje_sobre_100'])
        self.assertEqual(enforce_verdict({},v,CFG)['veredicto'],'informacion_insuficiente')
    def test_refs(self):
        x={'evidencia_ids':['D0001','FAKE',5]}
        self.assertEqual(validate_refs(x,{'D0001'})['evidencia_ids'],['D0001'])
if __name__=='__main__':unittest.main()
