// Offline fixture runner. Owns only the child process and new temporary library.
const {spawn}=require('child_process');const fs=require('fs');const os=require('os');const path=require('path');
const root=fs.mkdtempSync(path.join(os.tmpdir(),'comic-browser-fixture-'));
const venvPython=path.resolve(__dirname,'../../.venv/bin/python');
const python=process.env.COMIC_PYTHON||(fs.existsSync(venvPython)?venvPython:'python3');
const env={...process.env,PYTHONDONTWRITEBYTECODE:'1',COMIC_BROWSER_ROOT:root,COMIC_BROWSER_MUTATE:'isolated',COMIC_BROWSER_SYNTHETIC:'1'};
const child=spawn(python,['-B',path.join(__dirname,'fixture.py'),root],{env,stdio:['ignore','pipe','inherit']});
let started=false,tests;
const timer=setTimeout(()=>{console.error('Fixture startup exceeded 30 seconds');child.kill();process.exitCode=1;},30000);
child.stdout.on('data',b=>{if(!started&&b.toString().includes('ready')){started=true;clearTimeout(timer);tests=spawn(process.execPath,[require.resolve('@playwright/test/cli'),'test'],{cwd:__dirname,env,stdio:'inherit'});tests.on('exit',code=>{process.exitCode=code||0;child.kill();console.log('Synthetic evidence:',root);});}});
child.on('exit',code=>{clearTimeout(timer);if(!started)process.exitCode=code||1;});
process.on('SIGINT',()=>{tests?.kill();child.kill();});
