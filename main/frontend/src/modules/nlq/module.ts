import QuestionAnswerIcon from '@mui/icons-material/QuestionAnswer';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'nlq',
  path: '/nlq',
  title: 'Ask the Data',
  icon: QuestionAnswerIcon,
  permission: 'ai:nlq',
  group: 'AI',
  order: 20,
  component: () => import('./NlqPage'),
};

export default def;
