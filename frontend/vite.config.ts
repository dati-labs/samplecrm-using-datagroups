import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// ES2022 keeps the top-level await that loads config.json before the first render.
export default defineConfig({ plugins: [react()], build: { target: 'es2022' } });
