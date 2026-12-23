// Node.js, no dependencies. Usage: node scene-layout.mjs recipe.json new-output-dir
import {readFileSync, mkdirSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
const [input,out] = process.argv.slice(2);
if (!input || !out) throw Error('Usage: node scene-layout.mjs recipe.json new-output-dir');
const {seed,chunks,side,cellM,assets} = JSON.parse(readFileSync(input,'utf8'));
if (!Number.isSafeInteger(seed) || !Array.isArray(chunks) || chunks.length!==2 || !chunks.every(n=>Number.isInteger(n)&&n>0&&n<=1024) || !Number.isInteger(side)||side<1||side>256||!Number.isFinite(cellM)||cellM<=0||!assets||Array.isArray(assets)||!Object.keys(assets).length||!Object.values(assets).every(v=>typeof v==='string'&&v.length)) throw Error('Invalid recipe');
const ids=Object.keys(assets).sort();
// Separate coordinate-based streams keep placements independent of chunk order.
function sample(x,z,k){let h=(seed^Math.imul(x,73856093)^Math.imul(z,19349663)^Math.imul(k,83492791))>>>0; h=Math.imul(h^(h>>>16),0x7feb352d); h=Math.imul(h^(h>>>15),0x846ca68b);return ((h^(h>>>16))>>>0)/4294967296;}
const occupied=(x,z)=>sample(x,z,0)<0.47;
mkdirSync(out); // Refuse to mix runs or overwrite assets.
const save=(name,value)=>writeFileSync(join(out,name),JSON.stringify(value));
for(let cz=0;cz<chunks[1];cz++)for(let cx=0;cx<chunks[0];cx++){
  const instances=[];
  for(let j=0;j<side;j++)for(let i=0;i<side;i++){
    const x=cx*side+i,z=cz*side+j;
    // One synchronous majority step; sample even outside this chunk (1-cell halo).
    let votes=0;for(let dz=-1;dz<=1;dz++)for(let dx=-1;dx<=1;dx++)votes+=occupied(x+dx,z+dz);
    if(votes<5)continue;
    instances.push({asset:ids[Math.floor(sample(x,z,1)*ids.length)],position:[(x+0.2+0.6*sample(x,z,2))*cellM,0,(z+0.2+0.6*sample(x,z,3))*cellM],yaw:sample(x,z,4)*2*Math.PI,scale:0.85+0.3*sample(x,z,5)});
  }
  save(`${cx}_${cz}.json`,instances);
}
save('scene.json',{version:1,seed,chunks,side,cellM,assets,units:'m',up:'Y',chunkFile:'{cx}_{cz}.json'});
