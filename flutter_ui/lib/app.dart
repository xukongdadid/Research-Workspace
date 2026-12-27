export 'design_tokens.dart';

enum AppSection {
  home,
  plan,
  progress,
  results,
  advisor,
  growth,
  preferences,
  ai,
}

const sectionLabels = <AppSection, String>{
  AppSection.home: '首页',
  AppSection.plan: '计划',
  AppSection.progress: '科研进展',
  AppSection.results: '成果管理',
  AppSection.advisor: '导师',
  AppSection.growth: '每日复盘',
  AppSection.preferences: '设置与偏好',
  AppSection.ai: 'AI助手',
};

const restrictedAccessMessage = '无权访问此内容或内容不存在';

bool hasBusinessAccess(Set<String> roles) =>
    roles.intersection({'student', 'advisor', 'subject_lead', 'admin', 'auditor'}).isNotEmpty;

List<String> securityDestinations(Set<String> roles) => [
  if (roles.intersection({'student', 'advisor', 'subject_lead'}).isNotEmpty) '项目协作',
  if (hasBusinessAccess(roles)) '工作台',
  if (roles.intersection({'advisor', 'subject_lead'}).isNotEmpty) '学生在读文献',
  '账号与安全',
  if (roles.intersection({
    'student',
    'advisor',
    'subject_lead',
    'admin',
  }).isNotEmpty)
    '组织成员',
  if (roles.intersection({
    'student',
    'advisor',
    'subject_lead',
    'admin',
    'auditor',
  }).isNotEmpty)
    '安全审计',
  if (roles.contains('admin')) '账号管理',
  if (roles.intersection({'admin', 'release_manager'}).isNotEmpty) '发布与运维',
];
