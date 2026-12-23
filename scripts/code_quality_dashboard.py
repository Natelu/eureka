#!/usr/bin/env python3
"""Python repository quality dashboard. Standard library only; optional pytest/coverage/ruff/radon integrations."""
import argparse, ast, collections, datetime, html, json, os, pathlib, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
EXCLUDE={'.git','.venv','venv','node_modules','__pycache__','.mypy_cache','.pytest_cache','.ruff_cache','dist','build','.tox','.idea','.next'}
TEST_DIRS={'tests','test','testing'}
def is_test(p):
    return bool(set(p.parts)&TEST_DIRS) or p.name.startswith('test_') or p.name.endswith('_test.py') or p.name=='conftest.py'
def scan(root):
    files=[]; funcs=[]; imports=collections.Counter(); errors=[]
    for base, dirs, names in os.walk(root):
        dirs[:]=sorted(d for d in dirs if d not in EXCLUDE and not d.startswith('.'))
        for name in sorted(names):
            if not name.endswith('.py'): continue
            p=pathlib.Path(base)/name; rel=p.relative_to(root); test=is_test(rel)
            try:
                source=p.read_text(encoding='utf-8-sig'); tree=ast.parse(source,filename=str(rel)); lines=source.splitlines()
                blank=sum(not s.strip() for s in lines); comments=sum(s.lstrip().startswith('#') for s in lines)
                rec={'path':str(rel),'loc':len(lines),'blank':blank,'comments':comments,'code':len(lines)-blank-comments,'test':test,'functions':0,'classes':0,'complexity_max':1,'complexity_avg':0,'long_functions':0}
                cs=[]
                for node in ast.walk(tree):
                    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                        rec['functions']+=1; length=(getattr(node,'end_lineno',node.lineno)-node.lineno+1)
                        complexity=1
                        for n in ast.walk(node):
                            if isinstance(n,(ast.If,ast.For,ast.AsyncFor,ast.While,ast.ExceptHandler,ast.IfExp,ast.Assert,ast.With,ast.AsyncWith,ast.Match)):
                                complexity+=1
                            elif isinstance(n,ast.BoolOp): complexity+=max(0,len(n.values)-1)
                            elif isinstance(n,ast.comprehension): complexity+=1+len(n.ifs)
                        cs.append(complexity)
                        if length>=60: rec['long_functions']+=1
                        funcs.append({'path':str(rel),'name':node.name,'line':node.lineno,'length':length,'complexity_proxy':complexity,'test':test})
                    elif isinstance(node,ast.ClassDef): rec['classes']+=1
                    elif isinstance(node,ast.Import):
                        for a in node.names: imports[a.name.split('.')[0]]+=1
                    elif isinstance(node,ast.ImportFrom) and node.module: imports[node.module.split('.')[0]]+=1
                rec['complexity_max']=max(cs,default=1); rec['complexity_avg']=round(sum(cs)/len(cs),2) if cs else 0
                files.append(rec)
            except (UnicodeError,SyntaxError,OSError) as e: errors.append({'path':str(rel),'error':str(e)})
    return files,funcs,imports,errors
def run_cmd(cmd,root,timeout):
    start=time.monotonic()
    try:
        r=subprocess.run(cmd,cwd=root,capture_output=True,text=True,timeout=timeout,check=False)
        return {'command':' '.join(cmd),'exit_code':r.returncode,'seconds':round(time.monotonic()-start,2),'stdout':r.stdout[-14000:],'stderr':r.stderr[-5000:]}
    except (OSError,subprocess.TimeoutExpired) as e:
        return {'command':' '.join(cmd),'error':str(e),'seconds':round(time.monotonic()-start,2)}
def main():
    ap=argparse.ArgumentParser(description='Generate a self-contained Python code quality dashboard')
    ap.add_argument('--root',default='.',help='Repository root')
    ap.add_argument('--output',default='reports/code-quality',help='Output folder, relative to repository root')
    ap.add_argument('--run-tests',action='store_true',help='Run pytest; may be slow')
    ap.add_argument('--run-ruff',action='store_true',help='Run Ruff if installed')
    ap.add_argument('--timeout',type=int,default=600,help='Per-command timeout in seconds')
    args=ap.parse_args(); root=pathlib.Path(args.root).resolve(); out=pathlib.Path(args.output); out=out if out.is_absolute() else root/out; out.mkdir(parents=True,exist_ok=True)
    files,funcs,imports,errors=scan(root)
    total=sum(f['loc'] for f in files); test=sum(f['loc'] for f in files if f['test']); src=total-test
    summary={'generated_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'root':str(root),'total_loc':total,'source_loc':src,'test_loc':test,'test_pct':round(100*test/total,2) if total else 0,'test_source_ratio':round(test/src,3) if src else None,'python_files':len(files),'test_files':sum(f['test'] for f in files),'functions':sum(f['functions'] for f in files),'classes':sum(f['classes'] for f in files),'long_functions_60plus':sum(f['long_functions'] for f in files),'complex_functions_proxy_15plus':sum(f['complexity_proxy']>=15 for f in funcs),'parse_errors':len(errors)}
    module=collections.defaultdict(lambda:{'source':0,'test':0,'files':0})
    for f in files:
        parts=pathlib.Path(f['path']).parts
        key=parts[0] if len(parts)>1 else '(root)'
        module[key]['test' if f['test'] else 'source']+=f['loc'];module[key]['files']+=1
    runs={}
    if args.run_tests:
        cmd=[sys.executable,'-m','pytest','-q','--durations=15','--junitxml='+str(out/'junit.xml')]
        runs['pytest']=run_cmd(cmd,root,args.timeout)
    if args.run_ruff:
        runs['ruff']=run_cmd(['ruff','check','.','--output-format','json'],root,args.timeout)
        try:
            issues=json.loads(runs['ruff'].get('stdout',''))
            runs['ruff']['issue_count']=len(issues)
            runs['ruff']['by_rule']=dict(collections.Counter(x.get('code','?') for x in issues).most_common(15))
        except (ValueError,TypeError): pass
    report={'summary':summary,'modules':dict(sorted(module.items(),key=lambda x:-(x[1]['source']+x[1]['test']))),'files':sorted(files,key=lambda x:-x['loc']),'hotspots':sorted((f for f in funcs if not f['test']),key=lambda x:(-x['complexity_proxy'],-x['length']))[:40],'imports':imports.most_common(30),'errors':errors,'runs':runs,'notes':['LOC counts physical lines including blank lines and comments.','Test detection is heuristic based on tests/test/testing folders and test_* / *_test.py names.','Complexity proxy is AST-based and is NOT Radon/McCabe cyclomatic complexity.','Test/source ratio is not test coverage.','Ruff and pytest are optional; their absence does not imply a pass.']}
    (out/'metrics.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    payload=json.dumps(report,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    page=r'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Python 代码质量评估</title><style>
:root{color-scheme:dark;--bg:#0b1220;--panel:#151f31;--edge:#2a3850;--muted:#94a3b8;--ink:#e2e8f0;--blue:#60a5fa;--green:#34d399;--amber:#fbbf24}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 system-ui,-apple-system,"PingFang SC",sans-serif}main{max-width:1200px;margin:auto;padding:30px 20px 60px}h1{font-size:28px;margin:0}h2{font-size:18px;margin:0 0 16px}p,.muted{color:var(--muted)}header{margin-bottom:26px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.card,.panel{background:var(--panel);border:1px solid var(--edge);border-radius:14px;padding:18px}.number{font-size:29px;font-weight:750;font-variant-numeric:tabular-nums}.section{margin-top:20px}.two{display:grid;grid-template-columns:1fr 1fr;gap:20px}.bar{display:flex;height:23px;border-radius:6px;overflow:hidden;background:#344256}.bar span{height:100%}.legend{display:flex;gap:22px;margin-top:12px}.dot{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:10px 9px;border-bottom:1px solid var(--edge);text-align:left}th{color:var(--muted);font-weight:600}td.num{text-align:right;font-variant-numeric:tabular-nums}code{font-size:12px;overflow-wrap:anywhere}input{background:#0b1220;border:1px solid var(--edge);border-radius:7px;color:var(--ink);padding:9px;width:100%;margin:0 0 10px}.mini{height:10px;background:#273449;border-radius:3px;overflow:hidden;min-width:90px}.mini span{display:block;height:100%;background:var(--blue)}.warning{color:var(--amber)}.ok{color:var(--green)}pre{white-space:pre-wrap;word-break:break-word;background:#0b1220;padding:14px;border-radius:8px;max-height:350px;overflow:auto}.note{font-size:12px}@media(max-width:800px){.two{grid-template-columns:1fr}main{padding:20px 12px}}</style></head><body><main><header><h1>Python Repository · 代码质量仪表盘</h1><p id="meta"></p></header><div id="cards" class="cards"></div><div class="two section"><section class="panel"><h2>代码构成</h2><div class="bar" id="ratio"></div><div class="legend"><span><i class="dot" style="background:var(--blue)"></i>源码 <b id="source"></b></span><span><i class="dot" style="background:var(--green)"></i>测试 <b id="test"></b></span></div><p class="note">物理行数包含空行与注释；测试文件按路径/文件名推断。</p></section><section class="panel"><h2>风险与质量信号</h2><div id="signals"></div><p class="note">复杂度为 AST 代理指标，不等于正式圈复杂度；行数比例不等于覆盖率。</p></section></div><div class="two section"><section class="panel"><h2>目录规模 TOP 12</h2><div id="modules"></div></section><section class="panel"><h2>可选工具执行结果</h2><div id="runs"></div></section></div><section class="panel section"><h2>高复杂度函数 TOP 30（非测试）</h2><div class="tablewrap"><table><thead><tr><th>文件</th><th>函数</th><th>行号</th><th>函数行数</th><th>复杂度代理值</th></tr></thead><tbody id="hotspots"></tbody></table></div></section><section class="panel section"><h2>文件清单</h2><input id="filter" placeholder="搜索文件路径，例如 agent、tools、tests"/><div class="tablewrap"><table><thead><tr><th>路径</th><th>类型</th><th>总行数</th><th>代码行</th><th>函数</th><th>最大复杂度代理值</th></tr></thead><tbody id="files"></tbody></table></div></section><section class="panel section"><h2>统计口径与限制</h2><ul id="notes"></ul><p class="note">结果文件 metrics.json 可用于历史趋势比较。推荐将报告目录加入 .gitignore。</p></section></main><script id="data" type="application/json">__PAYLOAD__</script><script>
const D=JSON.parse(document.getElementById('data').textContent),s=D.summary;const el=id=>document.getElementById(id),fmt=n=>Number(n??0).toLocaleString('zh-CN'),esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));el('meta').textContent=`${s.root} · ${s.generated_at} · ${fmt(s.python_files)} 个 Python 文件`;let card=[['总代码行数',fmt(s.total_loc)],['源码行数',fmt(s.source_loc)],['测试行数',fmt(s.test_loc)],['测试占比',s.test_pct+'%'],['测试/源码',s.test_source_ratio===null?'N/A':s.test_source_ratio+'×'],['函数总数',fmt(s.functions)],['≥60行函数',fmt(s.long_functions_60plus)],['高复杂度函数',fmt(s.complex_functions_proxy_15plus)]];el('cards').innerHTML=card.map(x=>`<div class="card"><div class="muted">${x[0]}</div><div class="number">${x[1]}</div></div>`).join('');el('ratio').innerHTML=`<span style="width:${100-s.test_pct}%;background:var(--blue)"></span><span style="width:${s.test_pct}%;background:var(--green)"></span>`;el('source').textContent=fmt(s.source_loc);el('test').textContent=fmt(s.test_loc);el('signals').innerHTML=`<p>解析失败文件：<strong class="${s.parse_errors?'warning':'ok'}">${s.parse_errors}</strong></p><p>非测试高复杂度函数（代理值 ≥15）：<strong>${s.complex_functions_proxy_15plus}</strong></p><p>长函数（≥60 行，含测试）：<strong>${s.long_functions_60plus}</strong></p>`;let mods=Object.entries(D.modules).slice(0,12),max=Math.max(1,...mods.map(x=>x[1].source+x[1].test));el('modules').innerHTML=mods.map(([k,v])=>`<div style="margin:12px 0"><div style="display:flex;justify-content:space-between;gap:8px"><code>${esc(k)}</code><span>${fmt(v.source+v.test)}</span></div><div class="mini"><span style="width:${(v.source+v.test)/max*100}%"></span></div></div>`).join('')||'<p>无 Python 文件</p>';el('runs').innerHTML=Object.keys(D.runs).length?Object.entries(D.runs).map(([k,v])=>`<p><b>${esc(k)}</b> · ${v.seconds}s · ${v.exit_code===0?'<span class="ok">成功</span>':v.exit_code===undefined?'<span class="warning">未运行成功</span>':'<span class="warning">退出码 '+v.exit_code+'</span>'}</p>${v.issue_count!==undefined?'<p>Ruff 问题数：'+v.issue_count+'</p>':''}<pre>${esc((v.stdout||v.stderr||v.error||'').slice(0,2000))}</pre>`).join(''):'<p>未执行 pytest / Ruff。可使用 --run-tests 和 --run-ruff 开启。</p>';el('hotspots').innerHTML=D.hotspots.slice(0,30).map(f=>`<tr><td><code>${esc(f.path)}</code></td><td>${esc(f.name)}</td><td class="num">${f.line}</td><td class="num">${f.length}</td><td class="num">${f.complexity_proxy}</td></tr>`).join('');function showFiles(){let q=el('filter').value.toLowerCase();el('files').innerHTML=D.files.filter(f=>f.path.toLowerCase().includes(q)).slice(0,250).map(f=>`<tr><td><code>${esc(f.path)}</code></td><td>${f.test?'测试':'源码'}</td><td class="num">${f.loc}</td><td class="num">${f.code}</td><td class="num">${f.functions}</td><td class="num">${f.complexity_max}</td></tr>`).join('')}el('filter').addEventListener('input',showFiles);showFiles();el('notes').innerHTML=D.notes.map(n=>`<li>${esc(n)}</li>`).join('');</script></body></html>'''
    (out/'index.html').write_text(page.replace('__PAYLOAD__',payload),encoding='utf-8')
    print('Report:',out/'index.html');print('Data:',out/'metrics.json');print(json.dumps(summary,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
