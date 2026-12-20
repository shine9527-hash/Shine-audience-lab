"""Exercise the offline calculator without needing a key. Node is optional."""
import json
from pathlib import Path
import unittest, shutil, subprocess
HTML=(Path(__file__).resolve().parents[1]/"room.html").read_text("utf8")
JS="function createPaper"+HTML.split('function createPaper',1)[1].split("$('keepPaper').onclick",1)[0]
@unittest.skipUnless(shutil.which("node"),"offline practice requires a browser or Node to test")
class Paper(unittest.TestCase):
    def runjs(self,code):
        result=subprocess.run(['node','-'],input="const crypto=require('node:crypto');\n"+JS+"\n"+code,encoding='utf8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
    def test_strict_private_fields(self):
        self.runjs("""
        const p=createPaper({jump_2s_pct:0,human_guess_pct:'0',recent5_settled_mean_pct:23,filename:'x.mp4',note:'secret'});
        const s=JSON.stringify(p);
        if(s.includes('secret')||s.includes('mp4')||readPaper(s).guess!==0)throw Error('unexpected fields');
        for(const delta of [{time:-1},{id:'unsafe'},{url:'x'},{last5:110},{guess:'0'},{estimate:null},{silent:1}]){
          let ok=false;try{readPaper(JSON.stringify({...p,...delta}))}catch(e){ok=true}
          if(!ok)throw Error('unexpected acceptance');
        }""")
    def test_missing_is_not_zero(self):
        self.runjs("""
        const s=resultLines(createPaper({jump_2s_pct:0}),0);
        if(s.includes('前五')||s.includes('首猜')||!s.includes('0.00')||!s.includes('不排名'))throw Error(s)
        """)
    def test_equal_error_and_winner(self):
        self.runjs("""
        const p=createPaper({jump_2s_pct:20,human_guess_pct:'30',recent5_settled_mean_pct:40});
        if(!resultLines(p,25).includes('并列')||!resultLines(p,40).includes('前五均值这次最接近'))throw Error('ranking')
        """)
