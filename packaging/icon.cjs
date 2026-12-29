const {Resvg} = require('@resvg/resvg-js')
const fs=require('fs')
const sizes=[16,20,24,32,40,48,64,96,128,256]
const svg=fs.readFileSync('frontend/app.svg')
const render=n=>new Resvg(svg,{fitTo:{mode:'width',value:n}}).render().asPng()
const header=Buffer.alloc(6+16*sizes.length)
header.writeUInt16LE(1,2)
header.writeUInt16LE(sizes.length,4)
let position=header.length
const imgs=sizes.map((size,i)=>{
  const img=render(size), start=6+16*i
  header[start]=header[start+1]=size%256
  header.writeUInt16LE(1,start+4)
  header.writeUInt16LE(32,start+6)
  header.writeUInt32LE(img.length,start+8)
  header.writeUInt32LE(position,start+12)
  position+=img.length
  return img
})
fs.writeFileSync('frontend/app.ico',Buffer.concat([header,...imgs]))
fs.writeFileSync(process.argv[2],render(256))
