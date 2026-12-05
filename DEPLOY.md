# School Smart Print - website on Vercel (free Hobby plan)

The website lives on Vercel. The school PC runs the School Smart Print program, which fetches print jobs
from this website and prints them. Teachers use one permanent link from any network.

This folder has only 6 functions (api/*.js), because the free plan allows at most 12.

## Deploy with the command line (Windows)
1. Node.js must be installed (use the "Node.js command prompt").
2. cd into this folder, then:   npm install      and      vercel login      (once)
3. First time only:            vercel            (answer: link to existing project? N for a new one; framework: Other)
4. In the Vercel dashboard > your project:
     Storage: connect a Blob store and an Upstash Redis database.
     Settings > Environment Variables (Production and Preview): SESSION_SECRET (long random text), AGENT_KEY (another long random text, 16+ characters)
5. Deploy:                      vercel --prod
6. Open  https://YOUR-PROJECT.vercel.app/api/teachers   - it should show {"names":[]}
7. On the school PC: Admin page > "Website link (Vercel)": paste the link and AGENT_KEY, Save, Test.

## Update later
Replace the files, then run:  vercel --prod
