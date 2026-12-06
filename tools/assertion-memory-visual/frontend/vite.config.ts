import { defineConfig } from 'vite';
const apiTarget=process.env.VISUAL_BASE_API_ORIGIN??'http://127.0.0.1:8893';
const apiOrigin=new URL(apiTarget);
if(apiOrigin.protocol!=='http:'||apiOrigin.hostname!=='127.0.0.1'||apiOrigin.username||apiOrigin.password||apiOrigin.pathname!=='/'||apiOrigin.search||apiOrigin.hash)throw new Error('VISUAL_BASE_API_ORIGIN must be an HTTP loopback origin');
export default defineConfig({root:'web',base:'./',build:{outDir:'dist',emptyOutDir:true,sourcemap:false},server:{host:'127.0.0.1',port:5173,strictPort:true,proxy:{'/api':{target:apiOrigin.origin,changeOrigin:false}}}});
