import type { RouteObject } from 'react-router'

import { AppLayout } from '../layouts/AppLayout'
import { ComingSoonPage } from '../pages/ComingSoonPage'
import { NotFoundPage } from '../pages/NotFoundPage'
import { OverviewPage } from '../pages/OverviewPage'
import { NAV_ITEMS } from './navigation'

export const routes: RouteObject[] = [
  {
    path: '/',
    element: <AppLayout />,
    children: [
      { index: true, element: <OverviewPage /> },
      ...NAV_ITEMS.filter((item) => !item.available).map((item) => ({
        path: item.path.replace(/^\//, ''),
        element: <ComingSoonPage item={item} />,
      })),
      { path: '*', element: <NotFoundPage /> },
    ],
  },
]
