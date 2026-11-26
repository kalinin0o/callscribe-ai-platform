import React from 'react';
import ReactDOM from 'react-dom/client';
import { createTheme, MantineProvider } from '@mantine/core';
import '@mantine/core/styles.css';
import './styles.css';
import { App } from './App';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <MantineProvider defaultColorScheme="light" theme={createTheme({
      primaryColor:'blue', defaultRadius:'md', fontFamily:'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
      headings:{fontFamily:'inherit',fontWeight:'650'},
      components:{Button:{defaultProps:{radius:'md',fw:600}},Paper:{defaultProps:{radius:'md'}},Table:{defaultProps:{verticalSpacing:'md',horizontalSpacing:'md'}}},
    })}>
      <App />
    </MantineProvider>
  </React.StrictMode>,
);
