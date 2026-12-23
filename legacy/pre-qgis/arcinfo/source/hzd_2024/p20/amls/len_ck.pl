open(IN,"../input/p20.csv") || die "Can't open ../input/p20.csv\n";
while(<IN>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$line_num++;
	for($i=0;$i<14;$i++){
		$len[$i]=length($fld[$i]);
		if($len_max[$i]<$len[$i]){
			$len_max[$i]=$len[$i];
			$len_max_line[$i]=$line_num;
		}
	}
}
for($i=0;$i<14;$i++){
	$it=$i+1;
	print "$it,$len_max[$i],$len_max_line[$i]\n";
}
